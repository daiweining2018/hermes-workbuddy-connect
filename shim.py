"""A loopback chat shim: the request path, owned by this plugin and talking upstream directly.

参考：dsh-workbuddy-connect（MIT, Corrine Hu）— shim 的加固骨架：随机端口、进程内
随机 secret + `timingSafeEqual` 常量时间比对、四重入站校验（Host 回环 / Origin 回环 /
content-type 必须 JSON / bearer 必须匹配），以及「真实 token 不交给 pi-ai、由 shim
自己从 store 解析」这条分工。
改动：语言换成 Python 且不再起子进程（在原进程里监听 loopback）；请求改写从「桥接
进程」搬到本模块（渠道校验、off 档、排队码、会话标题路由）；新增 context_rescue 的
按会话认领、`_model_catalog()` 的勾选过滤。

The bridge translates and forwards, which is why everything that needs to touch
the request — channel-gate rewriting, the `off` reasoning tier, queue codes,
session-title routing — had nowhere to live. This module is that place: it
speaks OpenAI-compatible HTTP to Hermes, rewrites the body, sends it upstream
with the credential it holds, and streams the SSE back unchanged.

Design rules, in order of importance:

1. **Never invent a request.** Anything we do not understand is forwarded as-is.
2. **Never silently drop a failure.** Upstream business codes are translated to
   the wording the user needs, and the original body is kept for the log.
3. **Loopback only, and a token even then.** Another local process must not be
   able to spend this account's credits by guessing a port.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid

import body_report
import dsml
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


DEFAULT_PORT = 8791

#: Largest chat body we accept, in bytes. A long-but-legitimate request measured
#: here is ~3.5 MB; 64 MiB leaves generous headroom while refusing a runaway body
#: before it is read into memory. Without a cap, `_read_body` would allocate
#: whatever `Content-Length` claimed.
REQUEST_BODY_LIMIT = 64 * 1024 * 1024

#: Hostnames that may address a loopback service. `localhost` and the literal
#: loopback IPs only: the shim binds 127.0.0.1, so no other name is legitimate.
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


import local_store

def host_is_loopback(value: str | None) -> bool:
    """Is a `Host` header value one of the loopback names (port allowed)?

    This is the DNS-rebinding guard: a page on the open internet can point its own
    hostname at 127.0.0.1, and the browser will then send *that* hostname in `Host`
    while the request really lands on our loopback port. Checking the name is what
    distinguishes "our own process is calling us" from "some page reached us".
    """
    text = str(value or "").strip().lower()
    if not text:
        return False
    # Strip a port, and handle the bracketed IPv6 form.
    if text.startswith("["):
        closing = text.find("]")
        host = text[: closing + 1] if closing >= 0 else text
    elif text.count(":") > 1:
        # Bare IPv6 (no brackets): "::1" and "::1:8791" cannot be split on the
        # first colon — that yields an empty string, which is how a legitimate
        # "::1" was refused during the first run of the guard tests.
        host = text if text in {"::1"} else text.rsplit(":", 1)[0]
    elif ":" in text:
        host = text.split(":", 1)[0]
    else:
        host = text
    return host.strip("[]") in {"127.0.0.1", "localhost", "::1"}


def origin_is_loopback(value: str | None) -> bool:
    """Is an `Origin` header absent or a loopback origin?

    An absent Origin is normal for non-browser clients (the Hermes host, curl) and
    must stay allowed — rejecting it would break the only caller we intend. A
    present Origin must be loopback, because that means a browser page sent it and
    a page from anywhere else has no business talking to this port.
    """
    text = str(value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in {"null", "file://"}:
        # A sandboxed iframe or a local file: not loopback, so refuse.
        return False
    for prefix in ("http://", "https://"):
        if lowered.startswith(prefix):
            remainder = lowered[len(prefix):]
            return host_is_loopback(remainder.split("/", 1)[0])
    return False
# Report the plugin's own version, not a hand-maintained copy: /health said
# 0.5.0 while the plugin was 0.7.0, which is exactly the kind of drift that
# makes a live check lie.
try:
    from plugin_version import VERSION as SHIM_VERSION
except Exception:  # noqa: BLE001 - a standalone copy legitimately lacks this module
    SHIM_VERSION = "unknown"

# Models the upstream refuses `reasoning_effort: "off"` for. Sending it is not a
# cosmetic choice: the host treats an explicit tier as the default for every
# request that omits one — including /compact — so one wrong "off" turns that
# model's summarisation into a permanent 400 / 11133.
REFUSES_OFF_MODEL_IDS = frozenset({
    "deepseek-v4.1-flash", "deepseek-v4.1-flash-sg", "deepseek-v4-pro", "primary-model",
    "gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gemini-3.5-flash",
})

# The upstream answers "this channel is not allowed" with 11128 when a message
# carries another client's self-introduction. The table below is a SHAPE, not a
# phrase list: vendor changes its verb or version and a literal table silently
# stops matching, which is how a session gets permanently poisoned.
CHANNEL_GATE_PATTERNS = (
    re.compile(r"^\s*(?:You are|I am)\s+(?:an?\s+)?[A-Z][\w.]*,?(?:\s+[\w.,-]+){0,6}\s+"
               r"(?:created|made|built|developed|trained|designed)\s+by\s+[\w .,'-]{2,40}\.?$",
               re.IGNORECASE),
    re.compile(r"^\s*[A-Z][\w.]*,?(?:\s+[\w.,-]+){0,4}\s+is\s+(?:an?\s+)?[\w ]{0,30}"
               r"(?:assistant|model|agent)\s+(?:created|made|built|developed|trained)\s+by\s+"
               r"[\w .,'-]{2,40}\.?$",
               re.IGNORECASE),
)

QUEUE_CODES = {
    6020: "模型排队中：你排在第 {position} 位，队列共 {size} 个请求。请稍后重新发送这条消息，或换一个模型。",
    6021: "模型队列已满（共 {size} 个请求）。请稍后重试，或换一个模型。",
    6022: "该模型已达排队上限。请稍后重试，或换一个模型。",
}

OFF_TIER = "off"


# --------------------------------------------------------------------- state


def state_dir() -> Path:
    return Path(local_store.accounts_dir()).parent


def token_path() -> Path:
    return state_dir() / "shim-token"


def settings_path() -> Path:
    return state_dir() / "shim-settings.json"


def ensure_token() -> str:
    """A per-install secret. Rotating it is safe: only our provider reads it."""
    path = token_path()
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
    except OSError:
        pass
    return token


DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "channel_rewrite": True,
    "keep_prompt_last": False,
    "usage_identity": False,
    # Reuse one X-Conversation-ID per conversation prefix so the upstream's
    # implicit prefix cache actually hits. Turning it off restores the old
    # shape (a fresh id per request); it is on by default because the measured
    # cache gain is large and the key is only a cache hint.
    "stable_conversation_id": True,
    "session_title": {"enabled": False, "model": "wb-lite"},
    "device": {"enabled": True, "token_file": "", "fallback_to_virtual": True},
    # How often the card re-reads status. Upstream's default is 300s and its choices are
    # a fixed set; 0 turns the timer off. The card previously had no whole-card refresh at
    # all, so a signed-in account or a changed balance only appeared after a manual click.
    "poll_interval_ms": 300000,
    # The two spending tools. Off by default, matching upstream's `?? false`: registering a
    # tool that bills credits without the user asking is the one default that must not be
    # generous. `absent is not consent` — a missing key means no tool, not a free one.
    "image_tool": False,
    "video_tool": False,
    # Strip historical reasoning blocks before sending. ON by default and deliberately so: an
    # unsigned thinking block can never be replayed as reasoning, so its only wire contribution is
    # the prose that makes the upstream refuse the turn with 11128. The switch exists because a
    # setting a user cannot turn off is a setting they cannot diagnose.
    "drop_all_thinking": True,
}

#: The values a caller may set for `poll_interval_ms`. A fixed set rather than any
#: integer: a one-second poll would hit the upstream's own limiter and turn a convenience
#: into a source of 429s.
POLL_INTERVALS_MS = (0, 60000, 120000, 300000, 600000, 1800000)


def _display_name(name: str, model_id: str) -> str:
    """`GLM-5.3 · x0.79` — the label plus what it costs, as the app shows it.

    Kept separate from the catalog call so a missing multiplier degrades to the
    bare name rather than failing the whole list: the picker is more useful with
    an incomplete name than with no models at all.
    """
    label = str(name or model_id)
    try:
        import catalog  # noqa: PLC0415

        credits = catalog.multiplier(model_id)
    except Exception:  # noqa: BLE001 - a catalog read must not break the picker
        return label
    text = str(credits or "").strip()
    if not text:
        return label
    # Stored values look like "0.79" or already carry an `x`; normalise to one form.
    if not text.lower().startswith("x"):
        text = f"x{text}"
    return f"{label} · {text}"


def _model_ticked(model_id: str) -> bool:
    """Whether the card has this model ticked — the picker's only source of truth.

    `/v1/models` is what Hermes' model picker reads, so this is where "只显示勾选过的
    模型" has to be enforced. Three cases, and the ordering matters:

    * The user has saved at least one explicit choice for this region: honour it.
      Unticked means "do not offer this", which is the whole point of the menu.
    * Nothing has ever been saved (fresh install, or before the model screen was
      opened): offer everything. An empty picker hides the provider entirely, which
      is a worse failure than listing models nobody has decided about yet.
    * A row upstream cannot serve is never offered, regardless of the above — but
      that check lives in the caller so the "no saved choices" fallback cannot
      resurrect a dead placeholder.

    Read from `model_settings`, not from `overrides.json`: the shim runs in the
    plugin process and has the module; the provider's copy of the file is only
    written when a `catalog.json` exists beside it.
    """
    try:
        import model_settings  # noqa: PLC0415 - lazy, keeps shim import light

        saved = model_settings.load("cn")
    except Exception:  # noqa: BLE001 - an unreadable file must not empty the picker
        return True
    if not isinstance(saved, dict) or not saved:
        return True
    managed = any(
        isinstance(row, dict) and isinstance(row.get("enabled"), bool)
        for row in saved.values()
    )
    if not managed:
        return True
    row = saved.get(model_id)
    if not isinstance(row, dict):
        # No row at all means the card has never listed this model, so it has
        # certainly never been ticked. Offering it was the bug this function
        # exists to fix: the picker showed 54 models while five were ticked.
        # `model_settings.save` writes a row for every model on the screen, so a
        # model with no row is one the user has not decided about — and "not
        # decided" is not "yes".
        return False
    return row.get("enabled") is True


def _model_catalog() -> list[dict[str, Any]]:
    """The model list for `/v1/models`, built from the upstream roster.

    DSH's plugin never talks to a bridge: it reads the upstream roster itself, and
    that roster is strictly richer (68 models here vs the bridge's 23, because the
    app channel exposes more than the CLI channel does). So the direct roster is
    the primary source and the bridge is only a fallback for the case where our
    own credential chain cannot answer — a degraded list beats an empty one when
    the model picker is what the user is looking at.

    Returns OpenAI-shaped rows (`id` / `object` / `owned_by`), which is what the
    shim's `/v1/models` has always answered.
    """
    upstream = None
    try:
        import upstream  # noqa: PLC0415 - lazy, keeps shim import light

        roster = upstream.roster()
        if roster.get("ok") and roster.get("models"):
            rows = []
            for model in roster["models"]:
                model_id = model.get("id")
                if not model_id:
                    continue
                # Two filters, both required for the picker to agree with the card:
                #
                # 1. A row upstream cannot serve never enters the list. The CN
                #    config publishes two `Claude-*-Sonnet` placeholders whose
                #    first call answers `11102 service info not found`; offering
                #    them is offering a choice that can only fail.
                # 2. Only ticked models are offered. The card is a menu, and an
                #    unticked box means "do not offer this" — `/v1/models` used to
                #    return the whole 58-row roster, so Hermes' picker listed
                #    models the user had explicitly turned off.
                if model.get("unavailable"):
                    continue
                if not _model_ticked(model_id):
                    continue
                rows.append({
                    "id": model_id,
                    "object": "model",
                    "created": 0,
                    "owned_by": "workbuddy",
                    # The multiplier is part of the name upstream: a picker that
                    # shows only "GLM-5.3" hides that it costs 0.79 credits, and the
                    # choice between two models is often exactly that number.
                    # `catalog.multiplier` existed but nothing called it.
                    "display_name": _display_name(model.get("name") or model_id, model_id),
                })
            if rows:
                return rows
    except Exception:  # noqa: BLE001 - fall through to the bridge
        pass

    # Outside the try, `upstream` is the module or None. The import above binds it as
    # a local, so without this guard an ImportError left the fallback line below
    # raising UnboundLocalError instead of falling back — the exact opposite of what
    # the docstring promises.
    if upstream is None:
        return []
    data = upstream.roster()
    fallback = data if isinstance(data, list) else (data.get("models") or [])
    # The fallback reached upstream's roster through a different call, so it needs
    # the same two filters. Returning it raw was a second leak of the same kind:
    # every dead placeholder and every unticked model came back in.
    rows = []
    for model in fallback:
        if not isinstance(model, dict):
            continue
        model_id = model.get("id")
        if not model_id or model.get("unavailable") or not _model_ticked(model_id):
            continue
        rows.append({
            "id": model_id,
            "object": "model",
            "created": 0,
            "owned_by": "workbuddy",
            "display_name": _display_name(model.get("name") or model_id, model_id),
        })
    return rows


def settings() -> dict[str, Any]:
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return merged
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in merged and not isinstance(merged[key], dict):
                merged[key] = value
            elif key in merged and isinstance(value, dict):
                merged[key].update(value)
    return merged


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    current = settings()
    for key, value in (patch or {}).items():
        if key not in DEFAULT_SETTINGS:
            continue
        if isinstance(current.get(key), dict) and isinstance(value, dict):
            current[key].update(value)
        else:
            current[key] = value
    try:
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        import state_files

        state_files.write_json(settings_path(), current, indent=2)
    except OSError as failed:
        # Report it. Swallowing the error and returning `current` told the caller the setting was
        # saved when it was not, and the next read would silently disagree.
        return {**current, "saved": False, "error": f"设置未能写入：{failed}"}

    # Read back what actually landed. A write can return without raising and still leave a
    # different document (a replaced path, a filesystem that accepted the call and dropped it),
    # and only a read tells the two apart.
    try:
        landed = settings()
    except Exception:  # noqa: BLE001 - an unreadable file after a write is itself the answer
        landed = None
    if landed is None or _settings_differ(current, landed):
        return {**current, "saved": False,
                "error": "设置写入后读回的内容不一致，可能没有真正保存"}
    return {**current, "saved": True}


def _settings_differ(wanted: dict[str, Any], landed: dict[str, Any]) -> bool:
    """Whether any key the caller asked about differs in what came back.

    Only the keys present in `wanted` are compared: `settings()` fills in defaults, and a default
    the caller never mentioned is not a discrepancy.
    """
    if not isinstance(landed, dict):
        return True
    for key, value in wanted.items():
        if landed.get(key) != value:
            return True
    return False


# ----------------------------------------------------------------- rewriting


def scrub_identity_sentences(text: str) -> tuple[str, int]:
    """Drop self-introductions that the channel gate reads as another client.

    Anchored at line start and consumed to end of line: a mid-paragraph mention
    of a vendor is ordinary prose and must survive.
    """
    if not text:
        return text, 0
    removed = 0
    kept = []
    for line in text.split("\n"):
        if any(pattern.match(line) for pattern in CHANNEL_GATE_PATTERNS):
            removed += 1
            continue
        kept.append(line)
    return "\n".join(kept), removed


def rewrite_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Apply the channel-gate scrub to system/user text, leaving roles alone."""
    if not isinstance(messages, list):
        return messages, 0
    total = 0
    out = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        content = message.get("content")
        if isinstance(content, str) and message.get("role") in ("system", "user"):
            cleaned, removed = scrub_identity_sentences(content)
            if removed:
                total += removed
                message = {**message, "content": cleaned}
        out.append(message)
    return out, total


def clamp_reasoning(payload: dict[str, Any]) -> bool:
    """Refuse to send `off` for the nine models that answer it with 400 / 11133."""
    if payload.get("reasoning_effort") != OFF_TIER:
        return False
    if str(payload.get("model") or "") in REFUSES_OFF_MODEL_IDS:
        payload.pop("reasoning_effort", None)
        return True
    return False


def apply_default_reasoning(payload: dict[str, Any]) -> str | None:
    """Fill in the per-model default tier when the host expressed no preference.

    Hermes sends no reasoning field unless the user picks one, so a model whose
    declared middle tier is `high` would silently run at the upstream's own
    default — usually the cheapest. Only an *absent* field is filled: an explicit
    choice from the host always wins, and `off` is never injected.
    """
    if payload.get("reasoning_effort") or payload.get("reasoning"):
        return None
    model = str(payload.get("model") or "")
    if not model:
        return None
    try:
        import model_settings
    except Exception:  # noqa: BLE001 - optional module; absent means "no override"
        return None
    explicit = (model_settings.load().get(model) or {}).get("default_reasoning")
    if not explicit or str(explicit) == OFF_TIER:
        return None
    if model in REFUSES_OFF_MODEL_IDS and str(explicit) == OFF_TIER:
        return None
    payload["reasoning_effort"] = str(explicit)
    return str(explicit)


def hoist_real_prompt(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Move host-injected tail blocks ahead of the user's own words.

    The usage page's "request" column is the LAST user message, so injected
    reminders appended after the real input make that column useless. Only the
    known injection prefixes move; everything else keeps its order.
    """
    if not isinstance(messages, list):
        return messages, False
    injection = re.compile(r"^\s*(?:<(?:system-reminder|acp|runtime-context)\b|\[\d{4}-\d{2}-\d{2})",
                           re.IGNORECASE)
    moved = False
    out = list(messages)
    for index, message in enumerate(out):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        blocks = re.split(r"(?=\n\s*<(?:system-reminder|acp|runtime-context)\b)", content)
        if len(blocks) < 2:
            continue
        head, *tail = blocks
        if not any(injection.match(block.strip()) for block in tail):
            continue
        reordered = "".join(tail) + head
        if reordered != content:
            out[index] = {**message, "content": reordered}
            moved = True
    return out, moved


def is_session_title_request(messages: list[dict[str, Any]]) -> bool:
    """Recognise the host's title-generation call by its template, fail-closed."""
    if not isinstance(messages, list) or len(messages) != 1:
        return False
    message = messages[0]
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return "Generate the session title from this JSON array of human messages" in (text or "")


# ------------------------------------------------------- conversation identity

# A fixed domain tag keeps this key from ever colliding with a key the upstream
# might derive itself, and a NUL cannot occur in JSON text, so the parts below
# can be joined without an escaping scheme.
CONVERSATION_KEY_PREFIX = "hermes-workbuddy-connect/conversation/v1\0"


def message_text(message: Any) -> str:
    """Flatten one OpenAI message to text, ignoring non-text content parts."""
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [block["text"] for block in content
                 if isinstance(block, dict) and isinstance(block.get("text"), str)]
        return "\n".join(parts)
    return ""


def first_human_text(text: str) -> str:
    """The human's own words from a user turn, with host-injected blocks removed.

    The host appends (and sometimes prepends) system-reminder / acp / runtime
    context to the user's message. Those change every turn, so hashing them
    would produce a new key each request and no cache would ever hit.
    """
    if not text:
        return ""
    head = re.split(r"(?=\n\s*<(?:system-reminder|acp|runtime-context)\b)", text)[0]
    head = re.sub(r"^\s*<(?:system-reminder|acp|runtime-context)\b.*?</[^>]+>", "", head,
                  flags=re.IGNORECASE | re.DOTALL)
    head = re.sub(r"^\s*\[\d{4}-\d{2}-\d{2}[^\n]*\n?", "", head)
    return head.strip()


def conversation_key(body: Any) -> str | None:
    """A stable id for the part of a conversation that never changes.

    Model + first system prompt + first real user message is the longest prefix
    the host repeats verbatim on every turn, so hashing it lets the upstream
    reuse its implicit prefix cache instead of re-reading the same tokens.

    Two INDEPENDENT conversations that open with the same prefix therefore get
    the SAME key. That is the point of this header, not a bug: the value is a
    cache hint only, and identical prefixes deserve identical cache entries.

    Returns None when any of the three parts is missing. An empty string is not
    a prefix — padding a missing part with "" would collide unrelated requests.
    """
    if not isinstance(body, dict):
        return None
    model = body.get("model")
    if not isinstance(model, str) or not model:
        return None
    messages = body.get("messages")
    if not isinstance(messages, list):
        return None
    system_text = ""
    user_text = ""
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            text = message_text(message)
            if text and not system_text:
                system_text = text
        elif role == "user":
            text = first_human_text(message_text(message))
            if text and not user_text:
                user_text = text
        if system_text and user_text:
            break
    if not system_text or not user_text:
        return None
    material = CONVERSATION_KEY_PREFIX + "\0".join((model, system_text, user_text))
    # surrogatepass: a lone surrogate in the prompt must not raise here.
    return hashlib.sha256(material.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def conversation_mode(body: Any, config: dict[str, Any]) -> str:
    """`stable` | `per-request` | `absent` — what the outbound header will carry."""
    key = conversation_key(body)
    if key is None:
        return "absent"
    return "stable" if config.get("stable_conversation_id", True) else "per-request"


def conversation_headers(body: Any, *, config: dict[str, Any] | None = None
                         ) -> tuple[dict[str, str], str]:
    """Build the four conversation headers. Returns (headers, key mode).

    Only X-Conversation-ID is allowed to repeat across requests — that is the
    whole trick. The other three are per-request identities and must stay fresh,
    or the upstream treats a new turn as a retry of the previous one.
    """
    config = config if config is not None else settings()
    key = conversation_key(body)
    mode = conversation_mode(body, config)
    if mode == "stable":
        conversation_id = key or ""
    else:
        conversation_id = str(uuid.uuid4())
    return {
        "X-Conversation-ID": conversation_id,
        "X-Conversation-Request-ID": str(uuid.uuid4()),
        "X-Conversation-Message-ID": str(uuid.uuid4()),
        "X-Root-Request-ID": str(uuid.uuid4()),
    }, mode


# ------------------------------------------------------------ tool schemas


# `\uD800`-`\uDFFF` written as an escape (any hex case). The captured group is
# parsed as an int, so the D8xx-DFxx boundary is exact rather than a guessed
# character class.
SURROGATE_ESCAPE_RE = re.compile(r"\\[uU]([dD][0-9a-fA-F]{3})")

# Keys a tool carries its JSON schema under. `parameters` is the OpenAI shape we
# forward today; the rest are the synonyms other hosts emit for the same slot.
SCHEMA_KEYS = ("parameters", "input_schema", "inputSchema", "json_schema", "schema")


def _mentions_surrogate(value: str) -> bool:
    """True for an escaped surrogate, or for a real one (json.loads produces those)."""
    for match in SURROGATE_ESCAPE_RE.finditer(value):
        if 0xD800 <= int(match.group(1), 16) <= 0xDFFF:
            return True
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def _strip_patterns(node: Any) -> int:
    removed = 0
    if isinstance(node, dict):
        pattern = node.get("pattern")
        if isinstance(pattern, str) and _mentions_surrogate(pattern):
            del node["pattern"]
            removed += 1
        for value in node.values():
            removed += _strip_patterns(value)
    elif isinstance(node, list):
        for item in node:
            removed += _strip_patterns(item)
    return removed


def strip_surrogate_patterns(body: Any) -> int:
    """Delete `pattern` keys that carry UTF-16 surrogate escapes (upstream 11129).

    The upstream answers 400 / 11129 for such a schema. The fix is to drop that
    one key and nothing else: guessing an equivalent character class would
    change what the tool accepts, and editing any other field would break the
    byte-identical prefix the cache depends on.

    Only `pattern` is touched. The same literal in description / enum / const /
    default / format is accepted upstream and must survive untouched.

    Mutates the dicts it walks (in place, deleting keys only — key order and
    every remaining value stay byte-identical) and returns how many it removed.
    """
    if not isinstance(body, dict):
        return 0
    tools = body.get("tools")
    if not isinstance(tools, list):
        return 0
    removed = 0
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        for holder in (tool, tool.get("function"), tool.get("custom")):
            if not isinstance(holder, dict):
                continue
            for key in SCHEMA_KEYS:
                schema = holder.get(key)
                if isinstance(schema, dict):
                    removed += _strip_patterns(schema)
    return removed


def prepare_chat_body(payload: dict[str, Any], *, config: dict[str, Any] | None = None
                      ) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rewrite one chat request. Returns (body, report) — report says what changed."""
    config = config if config is not None else settings()
    body = dict(payload or {})
    report: dict[str, Any] = {"scrubbed": 0, "reasoning_off_clamped": False,
                             "prompt_hoisted": False, "title_routed": False}

    messages, scrubbed = rewrite_messages(body.get("messages") or [])
    if config.get("channel_rewrite", True):
        body["messages"] = messages
        report["scrubbed"] = scrubbed

    if clamp_reasoning(body):
        report["reasoning_off_clamped"] = True
    default_tier = apply_default_reasoning(body)
    if default_tier:
        report["reasoning_default"] = default_tier

    if config.get("keep_prompt_last"):
        hoisted, moved = hoist_real_prompt(body.get("messages") or [])
        body["messages"] = hoisted
        report["prompt_hoisted"] = moved

    # Historical reasoning goes before the request leaves. An unsigned thinking block from
    # another provider can never be replayed as reasoning — the request builder needs a
    # signature — so its only effect is the prose some layers manufacture from it, and that
    # prose makes the upstream refuse the whole turn with 11128.
    if config.get("drop_all_thinking", True):
        stripped = strip_historical_thinking(body)
        if stripped:
            report["thinking_stripped"] = stripped

    title = config.get("session_title") or {}
    if title.get("enabled") and is_session_title_request(body.get("messages") or []):
        body["model"] = title.get("model") or "wb-lite"
        report["title_routed"] = True

    # Tool schemas: drop only `pattern` keys the upstream refuses (400 / 11129).
    # Deep-copied first so the caller's payload keeps whatever it arrived with.
    if isinstance(body.get("tools"), list):
        body["tools"] = copy.deepcopy(body["tools"])
        report["surrogate_patterns_removed"] = strip_surrogate_patterns(body)
    else:
        report["surrogate_patterns_removed"] = 0

    # Which conversation identity this request will carry (see conversation_headers).
    report["conversation_key"] = conversation_mode(body, config)

    return body, report


# --------------------------------------------------------------- error text


def queue_message(code: int, body: Any) -> str | None:
    """Translate the three queue codes into the sentence a user can act on."""
    template = QUEUE_CODES.get(int(code)) if isinstance(code, int) or str(code).isdigit() else None
    if not template:
        return None
    data = body if isinstance(body, dict) else {}
    position = data.get("position") or data.get("queuePosition") or data.get("index")
    size = data.get("size") or data.get("queueSize") or data.get("total")
    return template.format(position=position if position is not None else "?",
                           size=size if size is not None else "?")


#: The plain rate-limit code. Declared here rather than imported from `upstream`, because
#: this module already translates upstream codes into sentences and a cross-module constant
#: would tie the wording to another file's numbering.
CODE_RATE_LIMIT = 6004
#: Model-wide saturation: every account is busy, not just this one. Retrying on the same
#: model cannot help; the remedy is waiting or switching models.
CODE_MODEL_BUSY = 14003

#: The two retryable refusals, and they had no sentence of their own. They are also the
#: opposite of the queue codes: these mean "try again shortly", the queue means "do not
#: retry, the wait is measured in hours". Leaving them to fall through to the upstream's raw
#: body made the two categories read alike.
RATE_LIMIT_ADVICE = "被限流：稍等一会儿再发，或换一个账号/模型。"
MODEL_BUSY_ADVICE = "模型当前满载（所有账号都在抢）：等一会儿再试，或换一个模型。"


def rate_limited_message(code: Any) -> str | None:
    """The sentence for a retryable refusal — unlike a queue, which is final."""
    try:
        value = int(code)
    except (TypeError, ValueError):
        return None
    if value == CODE_RATE_LIMIT:
        return RATE_LIMIT_ADVICE
    if value == CODE_MODEL_BUSY:
        return MODEL_BUSY_ADVICE
    return None


LONG_SESSION_ADVICE = (
    "会话太长，上游拒收这么大的请求体；请压缩/新建会话后重试。"
    "（本插件不会自动折叠历史后重发，这条请求就是原样失败的。）"
)


def is_oversized_request(status: int, text: str) -> bool:
    """Recognise the upstream's "your request body is too big" refusals.

    Three shapes are seen in the wild: an explicit `byte ceiling` / `byte limit`
    phrase, a `silent-direct` refusal, and a bare 422 whose body says the body
    is too long or exceeded. Only the *request body size* class is matched —
    a 429 or an ordinary 400 must keep its own explanation.
    """
    lowered = (text or "").lower()
    if not lowered:
        return False
    if "byte ceiling" in lowered or "byte limit" in lowered:
        return True
    if "silent-direct" in lowered and "refus" in lowered:
        return True
    if status == 422 and ("too long" in lowered or "exceed" in lowered):
        return True
    return False


def aggregate_sse(raw: bytes, model: str) -> dict[str, Any]:
    """把上游的 SSE 聚合成一个标准的 `chat.completion`。

    非流式客户端（例如辅助视觉调用）要的是 JSON，不是 `data:` 帧。上游只肯用流式
    回答，所以聚合这一层是必须的——少了它，客户端拿到的是 `: heartbeat` 开头的
    纯文本，报错信息会离真正原因很远。
    """
    import time as _time

    text = raw.decode("utf-8", "replace")
    content_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None
    usage: dict[str, Any] | None = None
    identifier = ""
    created = int(_time.time())

    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        chunk = line[6:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            frame = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(frame, dict):
            identifier = str(frame.get("id") or identifier)
            if isinstance(frame.get("usage"), dict):
                usage = frame["usage"]
            for choice in frame.get("choices") or []:
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    content_parts.append(piece)
                for call in delta.get("tool_calls") or []:
                    index = int(call.get("index") or 0)
                    slot = tool_calls.setdefault(index, {"id": "", "type": "function",
                                                         "function": {"name": "", "arguments": ""}})
                    if call.get("id"):
                        slot["id"] = call["id"]
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["function"]["name"] = function["name"]
                    if function.get("arguments"):
                        slot["function"]["arguments"] += function["arguments"]
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts) or None}
    if tool_calls:
        message["tool_calls"] = [tool_calls[index] for index in sorted(tool_calls)]
    result: dict[str, Any] = {
        "id": identifier or f"chatcmpl-{created}",
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "message": message,
                     "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop")}],
    }
    if usage:
        result["usage"] = usage
    return result


#: Headers that tell a retrying client a refusal is FINAL. Both clients in the stack check
#: `x-should-retry` before their status-based rules, so this is what stops a queue refusal
#: from consuming the host's retry budget: a queue measured in thousands cannot be cleared
#: by five in-place attempts with 0.5s→8s backoff.
#: The sentence shown when an answer was served by a different account than the chosen one.
#: Wording mirrors upstream's `failoverNoticeText` so the same message reads the same in both
#: hosts. Kept as a constant because the reason slot varies.
FAILOVER_NOTICE = "\n\n> [hermes-workbuddy-connect] 「{account}」{reason}，已改用池中另一个账号回答\n\n"
FAILOVER_REASON_DEFAULT = "被限流"


NO_RETRY_HEADERS = {"x-should-retry": "false", "retry-after": "0"}

#: How long the upstream may stay silent mid-stream before we give up, in seconds. Upstream
#: pins 300000 ms (5 min) for the same purpose. `urlopen(timeout=600)` bounds the WHOLE
#: request, so a stream that keeps sending a keep-alive every few seconds but never delivers
#: content can run for the full ten minutes with no answer; this bounds the gap BETWEEN
#: chunks instead, which is the thing that actually indicates a wedged connection.
STREAM_IDLE_TIMEOUT = 300.0


def _read_chunk(response: Any, size: int) -> bytes:
    """Read whatever is available now, up to `size` bytes.

    `HTTPResponse.read(n)` blocks until it has n bytes or the stream ends, which for
    an SSE relay means every small frame waits for the next 4 KiB before it is
    forwarded. `read1` does at most one socket read and returns what it got, so a
    frame is forwarded when it arrives. Measured on a chunked stream: 2.03 s to
    first byte with `read`, 0.01 s with `read1`.

    Falls back to `read` for a response object without `read1` (a test double, or
    another transport), so the relay never depends on one attribute existing.
    """
    reader: Any = getattr(response, "read1", None)
    data: Any = reader(size) if callable(reader) else response.read(size)
    return data if isinstance(data, bytes) else b""


def _report_account_failure(account_id: str, error: Any, raw_body: str) -> None:
    """Write one failed attempt into the pool's probe store.

    This is a MEASUREMENT, not a decision: it records what the upstream just said about this
    account so `pool.rank()` and `pool.suggest()` can demote it. Never raises — bookkeeping
    must not change the answer the caller sees.
    """
    if not account_id:
        return
    try:
        import pool

        detail = describe_failure(getattr(error, "code", 0), raw_body.encode("utf-8"))
        import upstream as _upstream

        pool.record_probe(account_id, {
            "ok": False,
            "reason": detail.get("friendly") or detail.get("upstream") or "",
            "retry_at": _upstream.parse_reset_time(raw_body),
            "outcome": "rate-limited" if getattr(error, "code", 0) == 429 else "failed",
        }, source="request")
    except Exception:  # noqa: BLE001 - never let bookkeeping fail a request
        return


#: Kinds where another account cannot help, so rotating only wastes a round trip (and, for
#: `model_busy`, writes a false rate-limit measurement onto a healthy account).
NOT_FAILOVER_WORTHY = frozenset({"client", "model_busy", "channel_reject", "model_queue"})

#: Pause before retrying on another account. The upstream uses 2000 ms: an immediate retry on a
#: companion account tends to hit the same volume limiter, because the limit is per-IP as well as
#: per-credential.
FAILOVER_ACCOUNT_GAP_SECONDS = 2.0


def failover_kind(status: int | None, text: str) -> str:
    """Classify a refusal into the kinds `isFailoverWorthy` reasons about.

    Deliberately coarse: the question is only "could another account survive this", not
    "what exactly went wrong" (that is `describe_failure`'s job).

    Order matters. A specific code beats the status: 11128 arrives as a 400 and IS refusable by
    another account's channel state, so checking the status first would classify it `client` and
    hide a case where rotation helps. Likewise 14003 and the queue codes arrive as 429.
    """
    body = (text or "").lower()
    if "11128" in body:
        return "channel_reject"
    if "14003" in body:
        return "model_busy"
    for code in QUEUE_CODES:
        if str(code) in body:
            return "model_queue"
    if status in (400, 404, 422):
        return "client"
    return "account"


def is_failover_worthy(kind: str) -> bool:
    """Whether rotating accounts could change the answer."""
    return str(kind or "account") not in NOT_FAILOVER_WORTHY


#: Query keys whose value must never be echoed back. Matched case-insensitively against the
#: key, including the `<something>_token` / `<something>_secret` families, because the platform
#: has used refresh_token, access_token and id_token at different times.
SECRET_QUERY_KEYS = (
    "code", "token", "refresh_token", "access_token", "id_token", "auth",
    "secret", "password", "session", "ticket",
)

#: A JWT: three base64url runs separated by dots. The middle segment is the payload, which is
#: where the account identity lives, so the whole thing goes.
_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b")

#: `key=value` wherever it appears. Deliberately not anchored to a leading `?` or `&`: these
#: arrive inside prose and in half-formed strings ("see refresh_token=abc now"), and requiring a
#: query separator missed exactly the cases that matter. The separator is captured when present so
#: the replacement keeps the shape of the original.
_QUERY_PAIR = re.compile(r"([?&]?)([A-Za-z0-9_.-]+)=([^&\s\"']+)")


def safe_message(text: Any, *, limit: int = 400) -> str:
    """A message safe to show a user, log, or return in an error body.

    Two redactions then a truncation. Truncation is last so a cut cannot hide a secret that
    started before the cut but ended after it — the redaction sees the whole value first.
    """
    raw = str(text or "")
    if not raw:
        return ""

    redacted = _JWT_PATTERN.sub("<jwt>", raw)

    def _mask(match: "re.Match[str]") -> str:
        separator, key, _value = match.group(1), match.group(2), match.group(3)
        lowered = key.lower()
        if lowered in SECRET_QUERY_KEYS or lowered.endswith(("_token", "_secret", "_key")):
            return f"{separator}{key}=<redacted>"
        return match.group(0)

    redacted = _QUERY_PAIR.sub(_mask, redacted)
    if limit and len(redacted) > limit:
        redacted = redacted[:limit].rstrip() + "…"
    return redacted


#: Content-block types that carry reasoning rather than answer.
THINKING_BLOCK_TYPES = frozenset({"thinking", "reasoning"})

#: Keys that hold reasoning directly on a message rather than in a content block.
THINKING_KEYS = ("reasoning_content", "reasoning", "thinking")

#: Field names a replayable reasoning block is signed with. The gateway accepts
#: reasoning only when it can verify the signature; an unsigned block is not
#: "reasoning the upstream declines", it is a block that CANNOT be reasoning.
_SIGNATURE_KEYS = ("signature", "thinkingSignature", "thinking_signature")


def _is_signed(block: dict[str, Any]) -> bool:
    for key in _SIGNATURE_KEYS:
        value = block.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def strip_historical_thinking(body: dict[str, Any]) -> int:
    """Remove reasoning from history that could never be replayed, and only that.

    The judgement is **signature, not provider**, and getting it the other way
    round is what made the earlier version destructive.

    The host's `foreignAssistant()` builds a cross-provider turn by flattening
    another model's thinking into `{type: 'text'}` blocks that carry no
    `thinkingSignature`. Two consequences follow, and only the second is a
    cleanup:

    * such a block can never be sent as reasoning — the request builder needs a
      signature — so its only reachable effect on the wire is the prose the
      flattening already made of it, and that prose is what the upstream refuses
      with `11128`;
    * a block that **is** signed is real reasoning this adapter produced. Dropping
      it discards the model's own train of thought and, worse, silently widens the
      request's content bucket (unsigned thinking counts as content), which is how
      a session's token count moved without the history changing.

    So: unsigned reasoning leaves, signed reasoning stays. Position is NOT part
    of the test — a bare `reasoning_content` string has no signature to check at
    all, and it is precisely the shape a flattened turn arrives in, so it goes
    wherever it appears. The only thing that keeps a block is a signature.
    """
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list) or len(messages) < 2:
        return 0
    changed = 0
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        touched = False
        content = message.get("content")
        if isinstance(content, list):
            kept = []
            for block in content:
                if (isinstance(block, dict)
                        and str(block.get("type") or "").lower() in THINKING_BLOCK_TYPES
                        and not _is_signed(block)):
                    touched = True
                    continue
                kept.append(block)
            if touched:
                message["content"] = kept
        for key in THINKING_KEYS:
            if key in message and message[key]:
                message.pop(key, None)
                touched = True
        if touched:
            changed += 1
    return changed


def describe_failure(status: int, raw: bytes) -> dict[str, Any]:
    """A failure worth showing: code, the upstream's own words, and our reading.

    Always returns readable text. An empty body is a real case (a gateway that closes
    the connection after the status line), and the first version returned `""` for
    both `upstream` and `friendly` — the card then rendered a blank error, which reads
    as "something is wrong but we will not say what".
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    try:
        document = json.loads(text)
    except ValueError:
        document = {}
    code = document.get("code") if isinstance(document, dict) else None
    message = queue_message(code, document) if code is not None else None
    if message is None and code is not None:
        # A plain rate limit gets its own sentence. It is retryable, which is the opposite
        # of the queue codes, and leaving it to the raw body made the two read alike.
        message = rate_limited_message(code)
    oversized = is_oversized_request(status, text)
    if message is None and oversized:
        message = LONG_SESSION_ADVICE

    said = ""
    if isinstance(document, dict):
        said = str(document.get("msg") or document.get("message") or document.get("error") or "")
    if not said.strip():
        said = text.strip()[:400]
    # Truncate whatever we ended up with: a `msg` field can carry the whole refused
    # request body, and this text goes into the log line and the card. The status and
    # code are reported separately, so the tail of a long message is not needed to
    # understand the failure.
    said = said.strip()[:400]
    if not said:
        # Nothing at all came back: name the status, because "HTTP 502" is at least
        # actionable and an empty string is not.
        said = f"上游返回 HTTP {status}，没有说明"
        if message is None:
            message = said
    return {
        "status": status,
        "code": code,
        "upstream": said,
        "friendly": message,
        "long_session": oversized,
    }


# ------------------------------------------------------------------- server


class ShimHandler(BaseHTTPRequestHandler):
    """OpenAI-compatible surface, forwarded to the upstream with our headers."""

    protocol_version = "HTTP/1.1"
    server_version = f"workbuddy-shim/{SHIM_VERSION}"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - stdlib name
        return  # the bridge already keeps the log; silence per-request noise

    # -- plumbing -----------------------------------------------------------
    def _authorised(self) -> bool:
        expected = ensure_token()
        given = self.headers.get("authorization") or ""
        if given.lower().startswith("bearer "):
            given = given[7:].strip()
        given = given or (self.headers.get("x-wb-shim") or "").strip()
        # Compare BYTES. `compare_digest` raises TypeError on two `str` operands that
        # are not ASCII-only, and header bytes >= 0x80 arrive here as latin-1
        # characters — so one header with a single high byte (`Bearer 令牌`) used to
        # raise straight out of the handler, closing the socket with no reply and no
        # log line. Any local process could do that with one request.
        try:
            return secrets.compare_digest(given.encode("utf-8", "surrogatepass"),
                                          expected.encode("utf-8", "surrogatepass"))
        except (TypeError, UnicodeError):
            return False

    def _origin_refused(self) -> str | None:
        """Why this request must not be served, or None when it may be.

        Two independent checks, because they catch different attacks:

        * `Host` must be a loopback name. A page whose DNS resolves to 127.0.0.1
          still sends its own hostname here (DNS rebinding), so the name is the
          only thing that tells "our caller" from "somebody's page".
        * `Origin`, when present, must be loopback. Browsers send it; other
          clients do not, so absence stays allowed.

        Neither replaces the bearer token: a valid token still wins no argument.
        They run first so a cross-origin caller learns nothing about the token.
        """
        if not host_is_loopback(self.headers.get("host")):
            return "Host 不是回环地址（防 DNS rebinding）"
        if not origin_is_loopback(self.headers.get("origin")):
            return "Origin 不是回环来源"
        return None

    def _body_too_large(self) -> int | None:
        """The declared length when it exceeds the cap, else None.

        Refusing on the declared length means an oversized body is never read
        into memory, which is the point of the limit.
        """
        raw = self.headers.get("content-length") or "0"
        try:
            length = int(raw)
        except (TypeError, ValueError):
            return None
        return length if length > REQUEST_BODY_LIMIT else None

    def _json(self, status: int, payload: dict[str, Any],
              headers: dict[str, str] | None = None) -> None:
        """Answer with JSON, plus any headers the caller needs.

        `headers` exists for the queue refusal: `x-should-retry: false` and
        `retry-after: 0` tell the host not to spend its retry budget on a queue it cannot
        clear (see NO_RETRY_HEADERS). Kept optional so every other answer is unchanged.
        """
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _read_body(self) -> dict[str, Any]:
        """The JSON object in the request body, or `{}` when there is not one.

        A malformed `Content-Length` used to raise `ValueError` straight out of the
        handler: the socket closed with no reply and no log line, so the client saw
        "connection was closed unexpectedly" for a header it could have been told
        about. Unparsable now means "no body", and the caller rejects that on its own
        terms (`messages` missing) instead of the handler dying.
        """
        raw_length = self.headers.get("content-length")
        try:
            length = int(raw_length or 0)
        except (TypeError, ValueError):
            length = 0
        if length < 0:
            length = 0
        raw = b""
        if length:
            try:
                raw = self.rfile.read(length)
            except (OSError, ValueError):
                return {}
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    # -- routes -------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        if self.path.startswith("/health"):
            # `/health` stays unauthenticated so the supervisor and the provider can probe
            # it with a bare `urlopen` (neither has the token at that point), but it is
            # NOT origin-exempt: it answers this machine's settings, and without the Host
            # check a page on the open internet could point its own hostname at 127.0.0.1
            # and read them through DNS rebinding. Upstream applies the same two guards
            # to `/healthz` before anything else.
            refusal = self._origin_refused()
            if refusal:
                self._json(403, {"error": {"message": refusal}})
                return
            self._json(200, {"ok": True, "version": SHIM_VERSION,
                             "settings": settings(), "port": self.server.server_address[1]})
            return
        if self.path.startswith("/v1/models"):
            # Same rebinding guard as the chat POST: the model list is information
            # about this machine, and a page from elsewhere has no claim on it.
            refusal = self._origin_refused()
            if refusal:
                self._json(403, {"error": {"message": refusal}})
                return
            if not self._authorised():
                self._json(401, {"error": {"message": "shim token 不匹配"}})
                return
            try:
                rows = _model_catalog()
            except Exception as exc:  # noqa: BLE001 - upstream failure must surface as a 502, not a crash
                self._json(502, {"error": {"message": str(exc)}})
                return
            self._json(200, {"object": "list", "data": rows})
            return
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        if not self.path.startswith("/v1/chat/completions"):
            self._json(404, {"error": {"message": "not found"}})
            return
        # Origin/Host before the token: a cross-origin caller should learn nothing
        # about whether their guess at the token was close.
        refusal = self._origin_refused()
        if refusal:
            log_event({"status": 403, "code": "origin_refused", "detail": refusal})
            self._json(403, {"error": {"message": refusal}})
            return
        oversized = self._body_too_large()
        if oversized is not None:
            log_event({"status": 413, "code": "body_too_large", "detail": oversized})
            self._json(413, {"error": {"message": f"请求体 {oversized} 字节超过上限 "
                                                  f"{REQUEST_BODY_LIMIT} 字节"}})
            return
        # The endpoint only speaks JSON; accepting anything else means parsing a
        # body whose shape we never agreed on.
        content_type = (self.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if content_type and content_type != "application/json":
            log_event({"status": 415, "code": "unsupported_media_type", "detail": content_type})
            self._json(415, {"error": {"message": f"Content-Type 必须是 application/json，收到 {content_type}"}})
            return
        if not self._authorised():
            # 说清是"没带"还是"带错"：这两种修法完全不同（前者是 key_env 没解析到，
            # 后者是令牌轮换过），一句"不匹配"会把排查送错方向。
            header = self.headers.get("authorization") or ""
            message = ("shim token 缺失：请求没带 Authorization（检查 config.yaml 的 key_env）"
                       if not header.strip()
                       else "shim token 不匹配：请求带了令牌但与 ~/.workbuddy2api/shim-token 不同")
            log_event({"status": 401, "code": "shim_auth", "detail": "missing" if not header.strip() else "mismatch"})
            self._json(401, {"error": {"message": safe_message(message)}})
            return
        payload = self._read_body()
        config = settings()
        # 上游只支持流式（非流式会被 11101 拒绝），所以我们总是按流式发；
        # 但**客户端**要不要流式必须记住：否则一个非流式调用会收到 SSE 字节，
        # 表现为 "LLM returned invalid response (type=str): ': heartbeat ...'"。
        wants_stream = bool(payload.get("stream")) if isinstance(payload, dict) else False
        body, report = prepare_chat_body(payload, config=config)
        report["client_stream"] = wants_stream
        body.setdefault("stream", True)
        # A crash inside the forward path used to close the socket with no reply,
        # which the client sees as "connection was closed unexpectedly" and the log
        # records nothing — the failure is invisible from both ends. Answer 500 with
        # the exception's own words instead, and record it.
        try:
            self._forward(body, report, config)
        except Exception as exc:  # noqa: BLE001 - last resort for one request
            import traceback

            detail = traceback.format_exc()
            log_event({"status": 500, "code": "shim_crashed",
                       "model": body.get("model"),
                       "detail": f"{type(exc).__name__}: {exc}"[:200]})
            try:
                self._json(500, {"error": {
                    "message": f"插件内部错误：{type(exc).__name__}: {exc}",
                    "type": "shim_internal_error",
                    "traceback": detail.splitlines()[-12:],
                }})
            except Exception:  # noqa: BLE001 - headers may already be sent
                pass

    def _dsml_transformer(self, body: dict[str, Any]):
        """Recover tool calls the model wrote into the text (see `dsml.py`).

        Gate 3 lives here: no declared tools means no transformer at all, so a
        plain chat turn pays nothing for a defect that cannot happen in it.
        """
        if not body.get("stream"):
            return None
        names = dsml.declared_names(body.get("tools"))
        if not names:
            return None
        return dsml.SseTransformer(
            dsml.StreamRecoverer(names, tool_choice=body.get("tool_choice"))
        )

    # -- upstream -----------------------------------------------------------
    def _forward(self, body: dict[str, Any], report: dict[str, Any],
                 config: dict[str, Any]) -> None:
        import channel_continue
        import context_rescue
        import upstream

        region = "global" if (self.headers.get("x-wb-region") or "").lower() == "global" else "cn"
        # Who serves. With the pool on, the ranking decides and the saved choice is not
        # consulted — that is what the switch means, and why the card reports "当前使用"
        # separately from the account list. With it off, `serving_account` answers the
        # saved choice and the previous behaviour stands.
        import rotation

        chosen_id = rotation.serving_account(region)
        credential = (
            upstream.credential_for_id(chosen_id, region) if chosen_id else None
        ) or upstream.credential_for_region(region) or upstream.active_credential()
        if credential is None:
            self._json(503, {"error": {"message": "没有可用的账号凭证"}})
            return
        report["serving_account"] = str(credential.get("id") or "")
        headers = upstream._base_headers(credential)  # noqa: SLF001 - same package
        headers["Accept"] = "text/event-stream" if body.get("stream") else "application/json"
        if config.get("usage_identity"):
            headers["X-IDE-Name"] = "WorkBuddy"
            headers["X-IDE-Type"] = "CLI"
        # Conversation identity: one stable X-Conversation-ID per conversation
        # prefix (cache hint), three fresh per-request ids. See conversation_headers.
        conversation, _mode = conversation_headers(body, config=config)
        headers.update(conversation)
        # Device identity: real token when a fresh one is configured, otherwise the
        # derived pair — never both (see device.py).
        import device

        identity = device.identity_for(credential, config=config)
        headers.update(identity["headers"])
        report["device_tier"] = identity["tier"]
        # What this request actually sends, and how it compares with the last one
        # of the same conversation (see body_report.py).
        composition = body_report.composition(body)
        report["body"] = body_report.compact(composition)
        report["grew"] = body_report.growth(
            composition, report.get("conversation_key") or "default"
        )["delta"]
        started = time.monotonic()
        sent = 0
        url = upstream._chat_base(credential) + upstream.CHAT_PATH  # noqa: SLF001
        data = json.dumps(body).encode("utf-8")
        # One retry after a refresh: a 401 means the token died, and the token is
        # ours now (credentials.py), so refreshing IS the fix. A second 401 is a
        # real auth problem and goes to the caller untouched.
        attempt = 0
        failure: Exception | None = None
        while True:
            request = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                response = urllib.request.urlopen(request, timeout=600)
                break
            except urllib.error.HTTPError as error:
                # 先读一次错误体：上下文溢出和渠道拒绝都藏在里面，不能只看状态码。
                try:
                    failure_text = error.read().decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    failure_text = ""
                error.__dict__["_body"] = failure_text

                if attempt == 0 and context_rescue.looks_like_overflow(error.code, failure_text):
                    # One rescue per conversation at a time. Two overflowed requests for the same
                    # conversation would otherwise BOTH fold history and BOTH resend a full
                    # request, so the upstream reads the conversation twice and one answer is
                    # discarded. The second request skips the rescue and fails with the upstream
                    # own message: one request lost instead of three.
                    conversation = report.get("conversation_key") or ""
                    if not context_rescue.claim(conversation):
                        report["rescue_skipped"] = "another rescue is in flight"
                    else:
                        try:
                            rescue = context_rescue.rescue(
                            body,
                            # Fold to the ratio this refusal implies: a byte ceiling wants the
                            # payload shrunk hard, a window overflow wants room left for the
                            # answer. One fixed count for both either loses context that was
                            # fine or retries into the same refusal.
                            target_ratio=context_rescue.keep_ratio_for(failure_text))
                            if rescue:
                                attempt = 1
                                report["rescue"] = rescue
                                log_event({"model": body.get("model"), "status": error.code,
                                           "code": "context_rescue", "rescue": rescue})
                                data = json.dumps(body).encode("utf-8")
                                continue
                        finally:
                            context_rescue.release(conversation)

                if '"code":11128' in failure_text.replace(" ", "") or "11128" in failure_text:
                    # 第一级：只给 system 加中性头。网关的前缀门读的是 offset 0，把
                    # system 挪开就够了，而 system 不是模型自己的历史、不会被模仿
                    # （#297）。这一级不改 assistant / user 一个字节，所以它不会像
                    # `forceNeutralHead` 那样每次救援都往出站文本里塞东西。
                    if attempt == 0:
                        import channel_rescue

                        before: dict[str, Any] = {}
                        try:
                            before = json.loads(json.dumps(body))  # 快照：apply 是就地改的
                            headed = channel_rescue.apply(body)
                        except Exception as exc:  # noqa: BLE001 - 救援失败不能连累原请求
                            headed = None
                            report["rescue_error"] = f"{type(exc).__name__}: {exc}"
                        if headed is not None:
                            attempt = 1
                            report["channel_rescue"] = channel_rescue.describe(before, headed)
                            data = json.dumps(body).encode("utf-8")
                            log_event({"model": body.get("model"), "status": error.code,
                                       "code": "channel_system_head"})
                            continue
                        # `apply()` 返回 None = 没有 system 可改（或已经加过）。如实
                        # 记下来再走下一级，不重发同一份字节。
                        report["channel_rescue_skipped"] = "no system message to head"

                    go, why = channel_continue.should_continue("11128", attempts=attempt,
                                                               saw_tool_calls=False)
                    if go:
                        attempt = 1
                        body = channel_continue.append_continue(body)
                        report["continued"] = True
                        data = json.dumps(body).encode("utf-8")
                        log_event({"model": body.get("model"), "status": error.code,
                                   "code": "channel_continue"})
                        continue
                    report["continue_skipped"] = why

                if attempt == 0 and error.code in (401, 403):
                    if upstream.refresh_credential(credential):
                        attempt = 1
                        credential = (
                            upstream.credential_for_region(region)
                            or upstream.active_credential()
                            or credential
                        )
                        url = upstream._chat_base(credential) + upstream.CHAT_PATH  # noqa: SLF001
                        headers["Authorization"] = f"Bearer {credential['token']}"
                        log_event({"model": body.get("model"), "status": error.code,
                                   "code": "token_refresh", "refresh": "retried"})
                        continue
                # Rotate when another account could change the answer. `rotation.should_rotate`
                # owns that decision: 429/402/401/403/502/5xx are the account's own state, while
                # 400/404/422 are the request's, and 11128 / 14003 / queue codes are the request's
                # or the model's — rotating those spends a second account to be told the same
                # thing (and, for 14003, writes a false rate-limit onto a healthy account).
                current_id = str(credential.get("id") or "")
                # Pass the classification we already computed: it is authoritative for the
                # codes whose status lies about what failed (14003 is a 429 about the model,
                # 11128 is a 400 about the request).
                _kind = failover_kind(error.code, failure_text)
                if rotation.should_rotate(error.code, failure_text, _kind):
                    # Record the failure BEFORE moving on, so the NEXT request starts from a
                    # usable account instead of hitting this limiter again first. 400 is skipped
                    # inside `record_failure` for the reason above.
                    rotation.record_failure(
                        current_id, status=error.code, text=failure_text,
                        retry_at=upstream.parse_reset_time(failure_text), region=region)
                    # Walk the rest of the pool rather than trying exactly one more account:
                    # with several members, one companion account is often throttled by the
                    # same per-IP limiter, and stopping there reports a failure the pool could
                    # have survived.
                    if report.get("failover_from") is None:
                        report["failover_from"] = current_id
                    tried = report.setdefault("accounts_tried", [])
                    if current_id and current_id not in tried:
                        tried.append(current_id)
                    nxt = next((candidate for candidate in rotation.plan(region, exclude=tried)
                                if candidate), "")
                    rotated = upstream.credential_for_id(nxt, region) if nxt else None
                    if rotated:
                        # A companion account tends to hit the same volume limiter, because the
                        # limit is per-IP as well as per-credential.
                        rotation.sleep_between()
                        credential = rotated
                        url = upstream._chat_base(credential) + upstream.CHAT_PATH  # noqa: SLF001
                        headers.update(upstream._base_headers(credential))  # noqa: SLF001
                        headers["Authorization"] = f"Bearer {credential['token']}"
                        # The answer now comes from a different account than the user chose;
                        # record it so the reply can say so.
                        report["served_by"] = str(credential.get("id") or "")
                        report["serving_account"] = str(credential.get("id") or "")
                        log_event({"model": body.get("model"), "status": error.code,
                                   "code": "account_rotate", "refresh": "retried",
                                   "from": current_id, "account": credential.get("id")})
                        # One warn per rotation, in the host's own log. The user chose an
                        # account and got another one's answer; that must be visible
                        # without reading the plugin's JSONL.
                        LOGGER.warning(
                            "workbuddy: 账号 %s 返回 %s，已切换到 %s 重试（model=%s）",
                            current_id or "?", error.code, credential.get("id") or "?",
                            body.get("model"))
                        # A fresh account deserves the same one-shot recoveries the first one
                        # got: a 401 on THIS account can still be fixed by refreshing ITS token.
                        attempt = 0
                        continue
                failure = error
                break
            except (urllib.error.URLError, OSError) as error:
                self._json(502, {"error": {"message": f"连不上上游：{error}", "rewrite": report}})
                return

        if failure is not None:
            error = failure
            raw = (error.__dict__.get("_body") or "").encode("utf-8")
            detail = describe_failure(error.code, raw)
            log_event({"model": body.get("model"), "status": error.code, "code": detail["code"],
                       "scrubbed": report.get("scrubbed", 0),
                       "device": report.get("device_tier"),
                       "body": report.get("body"),
                       "grew": report.get("grew"),
                       "msg": (detail["upstream"] or "")[:160]})
            message = detail["friendly"] or detail["upstream"] or f"HTTP {error.code}"
            # State how many accounts were tried. A user who turned the pool on and still
            # sees a 429 must be able to tell "rotation ran out of members" from "rotation
            # never ran" — those need different fixes, and the bare upstream error reads
            # identically in both cases.
            tried_text = rotation.describe_attempts(report.get("accounts_tried") or [])
            if tried_text:
                message = f"{message}（{tried_text}）"
            if error.code in (401, 403):
                # 被拒之后：先问"换账号有没有用"，再决定建议重新登录——
                # 这两件事的修法完全不同（见 credential_recovery.py）。
                try:
                    import credential_recovery

                    recovery = credential_recovery.recover(region, str(credential.get("id") or ""))
                    message = f"{message}｜{credential_recovery.describe(recovery)}"
                    report["recovery"] = recovery
                except Exception:  # noqa: BLE001 - 建议失败不该改变错误本身
                    pass
            # A queue refusal is final: the position is in the message and resending cannot
            # change it. Without these headers the host's own 429 handling retries five
            # times with backoff, spending real requests to be told the same number.
            code = detail.get("code")
            try:
                queued = int(code) in QUEUE_CODES if code is not None else False
            except (TypeError, ValueError):
                queued = False
            self._json(error.code, {"error": {"message": safe_message(message), "code": detail["code"],
                                              "type": "upstream_error", "rewrite": report}},
                       NO_RETRY_HEADERS if queued else None)
            return

        if not report.get("client_stream"):
            # 非流式调用：上游仍回 SSE，这里聚合成一个标准 chat.completion。
            raw = b""
            try:
                while True:
                    chunk = response.read(4096)
                    if not chunk:
                        break
                    raw += chunk
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                try:
                    response.close()
                except Exception:  # noqa: BLE001 - closing a dead socket is not actionable
                    pass
            payload_json = aggregate_sse(raw, str(body.get("model") or ""))
            elapsed = max(time.monotonic() - started, 0.001)
            log_event({"model": body.get("model"), "status": 200, "code": None,
                       "scrubbed": report.get("scrubbed", 0),
                       "device": report.get("device_tier"),
                       "body": report.get("body"), "grew": report.get("grew"),
                       "ms": int(elapsed * 1000), "out": len(raw),
                       "aggregated": True})
            self._json(200, payload_json)
            return

        content_type = response.headers.get("content-type") or "text/event-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        transformer = self._dsml_transformer(body)
        # 只留最后一小段：上游在末尾的 usage 帧里给 completion_tokens，
        # 有了它才算得出真正的 tokens/s（bps 只是字节速度，不等于模型速度）。
        snippet = ""
        first_token_at: float | None = None
        # One failover notice, emitted before the first content frame. Emitting it first is the
        # safety property: after the model has produced prose, inserting text would interleave
        # two answers. Upstream holds every frame to achieve the same end; a forwarder that does
        # not hold can still put the notice ahead of the first byte of content.
        notice_frame = b""
        if (report.get("failover_from") and report.get("served_by")
                and report["served_by"] != report["failover_from"]):
            _text = FAILOVER_NOTICE.format(
                account=report.get("failover_from"),
                reason=report.get("failover_reason") or FAILOVER_REASON_DEFAULT)
            _payload = {"choices": [{"index": 0,
                                     "delta": {"role": "assistant", "content": _text}}]}
            notice_frame = ("data: " + json.dumps(_payload, ensure_ascii=False) + "\n\n").encode("utf-8")
        notice_sent = False
        last_chunk_at = time.monotonic()
        try:
            while True:
                # `read1`, not `read`: `read(n)` waits until n bytes or EOF, so a
                # stream sending one small frame at a time delivered nothing until
                # 4 KiB had accumulated — measured 2.03 s to first byte on a
                # 51-byte frame versus 0.01 s with `read1`. That is pure added
                # latency on every answer, and it also merged many frames into one
                # chunk, which the idle check and the notice injection both read
                # per chunk. `read1` returns as soon as any data is available.
                chunk = _read_chunk(response, 4096)
                if not chunk:
                    break
                try:
                    snippet = (snippet + chunk.decode("utf-8", "replace"))[-4096:]
                except Exception:  # noqa: BLE001 - a statistic failure must not stop the relay
                    snippet = ""
                if transformer is not None:
                    chunk = transformer.push(chunk)
                if not chunk:
                    continue
                # Bound the gap between chunks. A keep-alive every few seconds would
                # otherwise keep `urlopen`'s whole-request timeout from ever firing while no
                # answer arrives; this is the check that notices.
                now_monotonic = time.monotonic()
                if now_monotonic - last_chunk_at > STREAM_IDLE_TIMEOUT:
                    report["idle_timeout"] = int(now_monotonic - last_chunk_at)
                    log_event({"model": body.get("model"), "status": 200,
                               "code": "stream_idle_timeout",
                               "idle_s": int(now_monotonic - last_chunk_at)})
                    break
                last_chunk_at = now_monotonic
                if not notice_sent and notice_frame and b'"content"' in chunk:
                    # First real content: the notice goes immediately before it, so a reader
                    # sees "answered by another account" above the answer.
                    notice_sent = True
                    sent += len(notice_frame)
                    self.wfile.write(notice_frame)
                    self.wfile.flush()
                if first_token_at is None and b"content" in chunk:
                    first_token_at = time.monotonic()
                sent += len(chunk)
                self.wfile.write(chunk)
                self.wfile.flush()
            if transformer is not None:
                tail = transformer.finish()
                if tail:
                    sent += len(tail)
                    self.wfile.write(tail)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if transformer is not None:
                recoverer = transformer.recoverer
                if recoverer.recovered:
                    report["dsml"] = recoverer.recovered
                # markup 诊断：看到了几次、恢复了几次、拒绝原因（不含任何正文）
                if getattr(recoverer, "markup_seen", 0):
                    report["markup"] = {
                        "seen": recoverer.markup_seen,
                        "rejected": list(getattr(recoverer, "rejections", []))[:3],
                    }
            elapsed = max(time.monotonic() - started, 0.001)
            tokens = None
            try:
                match = re.findall('"completion_tokens"' + chr(92) + 's*:' + chr(92) + 's*(' + chr(92) + 'd+)', snippet)
                if match:
                    tokens = int(match[-1])
            except Exception:  # noqa: BLE001
                tokens = None
            log_event({"model": body.get("model"), "status": 200, "code": None,
                       "scrubbed": report.get("scrubbed", 0),
                       "device": report.get("device_tier"),
                       "dsml": report.get("dsml"),
                       "markup": report.get("markup"),
                       "body": report.get("body"),
                       "grew": report.get("grew"),
                       "ms": int(elapsed * 1000),
                       "out": sent,
                       "bps": int(sent / elapsed),
                       "ttft_ms": int((first_token_at - started) * 1000) if first_token_at else None,
                       "tokens": tokens,
                       "tps": round(tokens / elapsed, 1) if tokens else None})
            try:
                response.close()
            except Exception:  # noqa: BLE001 - closing a dead socket is not actionable
                pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


_state: dict[str, Any] = {"server": None, "thread": None, "port": None}


def start(port: int | None = None) -> dict[str, Any]:
    """Start the shim on loopback. Idempotent: a second call reports the first."""
    if _state["server"] is not None:
        return {"ok": True, "already": True, "port": _state["port"]}
    ensure_token()
    last_error = ""
    for candidate in ([port] if port else []) + [DEFAULT_PORT, 0]:
        try:
            server = _Server(("127.0.0.1", candidate), ShimHandler)
        except OSError as exc:
            last_error = str(exc)
            continue
        thread = threading.Thread(target=server.serve_forever, name="workbuddy-shim", daemon=True)
        thread.start()
        _state.update({"server": server, "thread": thread, "port": server.server_address[1]})
        return {"ok": True, "port": _state["port"], "token_file": str(token_path())}
    return {"ok": False, "error": last_error or "端口都被占用了"}


def stop() -> dict[str, Any]:
    server = _state.get("server")
    if server is None:
        return {"ok": True, "already": True}
    server.shutdown()
    server.server_close()
    _state.update({"server": None, "thread": None, "port": None})
    return {"ok": True}


def _probe_running(port: int | None) -> bool:
    """Is something actually answering our /health on *port*?

    `_state` is THIS process's memory, and the shim is an in-process daemon thread.
    So a CLI invocation — which is always a fresh process — saw an empty `_state`
    and reported "not running" while the port was served by the supervisor's own
    process. The report was about the reporter, not the service.

    Ask the port instead: that is the one fact every process can observe.
    """
    if not port:
        return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as response:
            return 200 <= response.status < 300
    except Exception:  # noqa: BLE001 - any failure means "not serving"
        return False


def status() -> dict[str, Any]:
    server = _state.get("server")
    local_port = _state.get("port")
    # Prefer this process's own knowledge, but never let a fresh process claim the
    # shim is down while something is serving the configured port.
    port = local_port or DEFAULT_PORT
    running = server is not None or _probe_running(port)
    return {
        "ok": True,
        "running": running,
        "port": port if running else None,
        "base_url": f"http://127.0.0.1:{port}/v1" if running else None,
        "token_file": str(token_path()),
        "settings": settings(),
        # Which answer we gave, so a surprising "running" is explainable.
        "source": "in-process" if server is not None else ("probe" if running else "none"),
    }


# ------------------------------------------------------------------- events


EVENTS_FILE_NAME = "shim-events.jsonl"
EVENTS_MAX_LINES = 4000


def events_path() -> Path:
    return state_dir() / EVENTS_FILE_NAME


#: Serialises `log_event`. Without it the size-trim step (read the file, keep the tail,
#: write it back) discards any line another thread appended between read and write.
#: Measured before the fix: 48 concurrent events produced 46 lines.
_EVENTS_LOCK = threading.Lock()


# The host reads this stream for warnings it should surface. A rotation is exactly that:
# the answer the user gets was paid for by a different account than the one they picked.
LOGGER = logging.getLogger("workbuddy.shim")


def log_event(record: dict[str, Any]) -> None:
    """One line per request outcome. Tiny on purpose — it is read, not audited.

    Kept as JSONL rather than a counter so a later question ("which model, which
    sentence") is still answerable. Capped by lines, not bytes: the file only
    needs to cover the recent window that decides whether auto-continue is worth
    building.
    """
    import time

    line = json.dumps({"at": int(time.time()), **record}, ensure_ascii=False)
    try:
        path = events_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # The lock covers the append AND the trim: the trim rewrites the whole file,
        # so two threads trimming at once lose each other's appends.
        with _EVENTS_LOCK:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
            if path.stat().st_size > 512 * 1024:
                keep = path.read_text(encoding="utf-8").splitlines()[-EVENTS_MAX_LINES:]
                path.write_text("\n".join(keep) + "\n", encoding="utf-8")
    except OSError:
        return


def stats(days: int = 7) -> dict[str, Any]:
    """What actually happened, so the next feature is chosen by evidence."""
    import time
    from collections import Counter

    cutoff = time.time() - days * 86400
    total = 0
    failures = 0
    channel = 0
    queue = 0
    scrubbed_lines = 0
    scrubbed_requests = 0
    by_model: Counter[str] = Counter()
    by_code: Counter[str] = Counter()
    recent: list[dict[str, Any]] = []
    sizes: list[int] = []
    speeds: list[int] = []
    durations: list[int] = []
    growths: list[int] = []
    dsml_hits = 0
    tool_chars_total = 0
    try:
        raw = events_path().read_text(encoding="utf-8")
    except OSError:
        raw = ""
    for line in raw.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("at", 0) < cutoff:
            continue
        total += 1
        code = record.get("code")
        model = str(record.get("model") or "?")
        by_model[model] += 1
        if record.get("scrubbed"):
            scrubbed_lines += int(record["scrubbed"])
            scrubbed_requests += 1
        if record.get("dsml"):
            dsml_hits += int(record["dsml"])
        body = record.get("body") if isinstance(record.get("body"), dict) else {}
        if isinstance(body.get("bytes"), int):
            sizes.append(body["bytes"])
        if isinstance(body.get("tool_chars"), int):
            tool_chars_total += body["tool_chars"]
        if isinstance(record.get("bps"), int) and record["bps"] > 0:
            speeds.append(record["bps"])
        if isinstance(record.get("ms"), int) and record["ms"] > 0:
            durations.append(record["ms"])
        if isinstance(record.get("grew"), int):
            growths.append(record["grew"])
        if code is None:
            continue
        failures += 1
        by_code[str(code)] += 1
        if str(code) == "11128":
            channel += 1
            recent.append(record)
        if str(code) in QUEUE_CODES:
            queue += 1
    return {
        "ok": True,
        "days": days,
        "requests": total,
        "failures": failures,
        "channel_reject": channel,
        "queue": queue,
        "scrubbed_requests": scrubbed_requests,
        "scrubbed_lines": scrubbed_lines,
        "by_code": dict(by_code.most_common(10)),
        "by_model": dict(by_model.most_common(10)),
        "recent_channel_reject": recent[-5:],
        "dsml_recovered": dsml_hits,
        "body": {
            "samples": len(sizes),
            "avg_bytes": int(sum(sizes) / len(sizes)) if sizes else 0,
            "p95_bytes": _percentile(sizes, 0.95),
            "max_bytes": max(sizes) if sizes else 0,
            "avg_tool_chars": int(tool_chars_total / len(sizes)) if sizes else 0,
        },
        "speed": {
            "samples": len(speeds),
            "p50_bps": _percentile(speeds, 0.50),
            "p10_bps": _percentile(speeds, 0.10),
            "p50_ms": _percentile(durations, 0.50),
        },
        "growth": {
            "samples": len(growths),
            "grew_requests": sum(1 for value in growths if value > 0),
            "max_growth": max(growths) if growths else 0,
        },
        "verdict": _verdict(total, channel),
    }


def _percentile(values: list[int], fraction: float) -> int:
    """Nearest-rank percentile. No interpolation: these are byte counts."""
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]





def _verdict(total: int, channel: int) -> str:
    """The decision this whole file exists to support, stated in one line."""
    if total == 0:
        return "还没有样本，先用几天"
    if channel == 0:
        return "改词已经挡住了：不需要自动继续"
    rate = channel / total
    if rate < 0.02:
        return f"11128 占 {rate:.1%}，低于 2%：不值得为它加续写，先看句式"
    return f"11128 占 {rate:.1%}：先修改词（句式漏了），再谈续写"