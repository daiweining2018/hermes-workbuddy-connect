"""hermes-workbuddy-connect — WorkBuddy models, accounts and credits in Hermes.

Two halves ship together:

* this plugin (``kind: standalone``) — service supervisor, tools, and the
  ``hermes workbuddy`` CLI;
* ``provider/`` (``kind: model-provider``) — registers the ``workbuddy``
  inference provider so ``--provider workbuddy`` / ``/model`` can pick the
  models the roster exposes.

Why a local service at all: WorkBuddy's gateway only accepts its own official clients.
``workbuddy2api`` (MIT, © Mayer) does the protocol and header rewriting and
speaks standard OpenAI on loopback; everything here supervises it and turns its
state into Hermes tools.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

# The plugin's own helpers are imported as top-level modules, so its root has to
# be importable (Hermes loads this file as a package ``__init__``).
_PLUGIN_ROOT = Path(__file__).resolve().parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

import catalog  # noqa: E402
import local_store  # noqa: E402
import overrides  # noqa: E402
import provider_install  # noqa: E402
import upstream  # noqa: E402

logger = logging.getLogger(__name__)

TOOLSET = "workbuddy"


# ── formatting helpers ────────────────────────────────────────────────────────

def _fmt_credits(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{value:,.2f}"
    return str(value) if value is not None else "未知"


def _region_label(backend: Any) -> str:
    return {"domestic": "国内版", "global": "国际版"}.get(str(backend or ""), str(backend or "?"))


# ── tools ─────────────────────────────────────────────────────────────────────

_IMAGE_SCHEMA = {
    "name": "workbuddy_image",
    "description": "用 WorkBuddy 账号生成图片（文生图）。返回保存到本机的文件路径，可直接作为 MEDIA: 展示。"
                   "模型默认取该区目录里带 text-to-image 标签的那一个（国内区 hunyuan-image-alpha）。"
                   "上游按实际扣费回报 credits，不预先报价。",
    "parameters": {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "画面描述，越具体越好"},
            "model": {"type": "string", "description": "可选，指定生图模型 id；默认用目录里的文生图模型"},
            "image": {"type": "string", "description": "可选，要编辑的源图片（URL 或本地路径）；给了它就是图生图"},
            "size": {"type": "string", "description": "尺寸，默认 1024x1024"},
            "n": {"type": "integer", "description": "张数，默认 1"},
        },
        "required": ["prompt"],
    },
}


_VIDEO_SCHEMA = {
    "name": "workbuddy_video",
    "description": "用 WorkBuddy 账号生成视频（文生视频；给了 image_url 就是图生视频）。"
                   "上游先返回任务 id 再轮询，通常几十秒到几分钟，最多等 7 分钟。"
                   "返回保存到本机的 mp4 路径。",
    "parameters": {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "画面/动作描述"},
            "model": {"type": "string", "description": "可选，指定视频模型 id（kling-video-v3 / minimax-video-h3）"},
            "seconds": {"type": "integer", "description": "时长秒数，默认 5"},
            "resolution": {"type": "string", "description": "分辨率，例如 720p；不填走上游默认"},
            "aspect_ratio": {"type": "string", "enum": ["16:9", "9:16", "1:1"], "description": "宽高比，默认 16:9（图生视频时忽略）"},
            "enable_audio": {"type": "boolean", "description": "是否带音轨，默认 true"},
            "negative_prompt": {"type": "string", "description": "可选，不希望出现的内容"},
        "image_url": {"type": "string", "description": "图生视频时的首帧图片 URL"},
        },
        "required": ["prompt"],
        "additionalProperties": False,
    },
}


_STATUS_SCHEMA = {
    "name": "workbuddy_status",
    "description": "查看 WorkBuddy 桥接健康状态、当前账号、剩余签到积分与 429 换号/自动签到设置。",
    "parameters": {"type": "object", "properties": {}, "required": []},
}


_MODELS_SCHEMA = {
    "name": "workbuddy_models",
    "description": "WorkBuddy 模型目录与逐模型设置。action=list（默认）列出模型：上下文、最大输出、图片/推理、"
                   "积分倍率；action=vision 用 model + vision 开关某个模型的图片输入。",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "vision"],
                       "description": "list 列目录（默认）；vision 调整某个模型的图片开关"},
            "query": {"type": "string", "description": "list 时按模型 id 或名称过滤，例如 glm、kimi、deepseek"},
            "refresh": {"type": "boolean", "description": "list 时重新读取已安装 workbuddy2api 的最新模型配置"},
            "model": {"type": "string", "description": "action=vision 时的模型 id，例如 kimi-k3-1"},
            "vision": {"type": "boolean", "description": "action=vision 时：true 开启 / false 关闭图片输入"},
        },
        "required": [],
    },
}


_ACCOUNTS_SCHEMA = {
    "name": "workbuddy_accounts",
    "description": "查看 WorkBuddy 账号池、切换当前账号，或读取/修改桥接设置（429 自动换号、自动签到）。",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "switch", "settings"],
                       "description": "list 列出账号；switch 切换账号；settings 读取或修改设置"},
            "account": {"type": "string", "description": "switch 时使用：昵称、uid 或 account id 前缀"},
            "auto_switch_on_429": {"type": "boolean", "description": "settings：限流时自动换号"},
            "auto_checkin_enabled": {"type": "boolean", "description": "settings：后台自动签到"},
        },
        "required": [],
    },
}


_CHECKIN_SCHEMA = {
    "name": "workbuddy_checkin",
    "description": "查看今日签到状态与连续天数，或执行一次签到领取积分。",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["status", "checkin"], "description": "status 查看；checkin 执行签到"},
        },
        "required": [],
    },
}


_LOGIN_SCHEMA = {
    "name": "workbuddy_login",
    "description": "发起 WorkBuddy 设备登录（国内版或国际版），返回验证链接/验证码，用于把新账号加入账号池。",
    "parameters": {
        "type": "object",
        "properties": {
            "backend": {"type": "string", "enum": ["domestic", "global"], "description": "国内版或国际版"},
        },
        "required": [],
    },
}


_SERVICE_SCHEMA = {
    "name": "workbuddy_service",
    "description": "管理 WorkBuddy 本地服务（进程内 shim）：查看状态、启动、停止或重启。",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["status", "start", "stop", "restart"]},
        },
        "required": [],
    },
}


_PROBE_SCHEMA = {
    "name": "workbuddy_probe",
    "description": "实测某个 WorkBuddy 模型此刻能否用：发一条真实体积（默认 25k 输入 token）的请求，"
                   "被限流时从上游响应体里读出恢复时间。会消耗积分，只在需要时调用。",
    "parameters": {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "模型 id，例如 glm-5.2"},
            "input_tokens": {"type": "integer", "description": "输入 token 数，可选 10000/20000/30000/50000/100000，默认 25000"},
        },
        "required": ["model"],
    },
}


def handle_status(args: dict[str, Any] | None = None) -> str:
    """Service health + account pool + credit ledger in one answer."""
    import shim as _shim
    state = _shim.status()
    if not state.get("running"):
        return (
            f"WorkBuddy 桥接未运行（{state.get('base_url')}）。\n"
            "说一句“启动 WorkBuddy 桥接”，或运行 `hermes workbuddy start`。"
        )
    lines = [
        f"桥接：运行中（{state['base_url']}）",
    ]
    # The credential line used to read `backend` / `authenticated` / `token_valid` /
    # `uptime_seconds` straight off `shim.status()` — keys that function has never
    # returned. `state.get(...)` therefore answered None forever, and the line printed
    # 「未登录｜令牌失效｜运行 ?」on a machine where the token demonstrably worked. A missing
    # key must not masquerade as a negative answer: each field is now derived from the
    # producer that actually owns it, and an absent answer reports 未知 rather than 否.
    view = upstream.accounts_view()
    accounts = (view.get("accounts") or []) if view.get("ok") else []
    active = next((item for item in accounts if item.get("active")), None)
    backend = (active or {}).get("backend") or ""
    try:
        import pool as _pool
        health = _pool.credential_health()
        rejected = list(health.get("rejected") or [])
        signed_out = bool(health.get("signed_out"))
    except Exception as exc:  # noqa: BLE001 - a status line must never raise
        rejected, signed_out = [], False
        auth_text = f"未知（{type(exc).__name__}）"
    else:
        if signed_out or not accounts:
            auth_text = "未登录"
        elif rejected:
            auth_text = f"{len(rejected)} 个账号凭据被拒"
        else:
            auth_text = "已登录"
    # 「令牌」只回答有据可查的事：本机存着令牌，且没有被上游拒。`expiresAt` 在真实登录
    # 记录里是 0，凭它算有效期纯属编造；不报一个假的有效/失效，只说「已保存」。
    if not accounts:
        token_text = "无凭据"
    elif rejected:
        token_text = f"{len(rejected)} 个被拒"
    else:
        token_text = "已保存"
    lines.append(
        f"后端：{_region_label(backend) if backend else '未知'}"
        f"｜鉴权：{auth_text}｜令牌：{token_text}"
    )
    # The model count must be the LIVE roster, not the bundled metadata size.
    # `catalog.load()` returns every id the seed knows about (64 today), while the
    # roster is what the upstream will actually serve after the exclusion pass —
    # 52 today, because `auto` / `fast-model` / `balanced-model` / `deep-model` are
    # task routers, not models (see upstream._is_excluded_model). Reporting the seed
    # size told the user "64 models" and then the picker offered 52.
    model_count = 0
    try:
        import upstream as _upstream
        roster = _upstream.roster()
        model_count = int(roster.get("count") or len(roster.get("models") or []))
    except Exception:  # noqa: BLE001 - a status line never blocks the report
        try:
            import catalog as _catalog
            model_count = len(_catalog.chat_models())
        except Exception:  # noqa: BLE001
            model_count = 0
    lines.append(f"可用模型：{model_count} 个")
    if view.get("ok"):
        if active:
            lines.append(
                f"当前账号：{active.get('nickname') or active.get('uid')}"
                f"（{_region_label(active.get('backend'))}，共 {len(accounts)} 个账号）"
            )
        settings = view.get("settings") or {}
        lines.append(
            f"设置：429 自动换号={'开' if settings.get('auto_switch_on_429') else '关'}"
            f"｜自动签到={'开' if settings.get('auto_checkin_enabled') else '关'}"
        )
    else:
        lines.append(f"账号池：读取失败（{view.get('error')}）")

    checkin = upstream.checkin_status()
    if checkin.get("ok"):
        lines.append(
            f"签到：今日{'已签' if checkin.get('today_checked_in') else '未签'}"
            f"｜连续 {checkin.get('streak_days', 0)} 天"
            f"｜累计签到积分 {_fmt_credits(checkin.get('total_credits'))}"
            f"（今日 +{_fmt_credits(checkin.get('today_credit'))}）"
        )
    else:
        lines.append(f"签到状态：不可用（{checkin.get('error')}）")
    return "\n".join(lines)


def handle_models(args: dict[str, Any] | None = None) -> str:
    args = args or {}
    query = str(args.get("query") or "").strip().lower()
    refresh = bool(args.get("refresh"))

    target = str(args.get("model") or "").strip()
    wants_toggle = str(args.get("action") or "").strip().lower() == "vision" or (
        target and "vision" in args and args.get("vision") is not None
    )
    if wants_toggle:
        if not target:
            return "请给出要调整的模型 id（参数 model）。"
        if args.get("vision") is None:
            return f"{target} 的图片输入当前状态：请同时给出 vision=true/false 来修改。"
        return _set_model_vision(target, bool(args["vision"]))

    # The roster is read straight from the upstream (the same channel the DSH
    # plugin uses); the roster is the source for models now.
    roster = upstream.roster(refresh=refresh)
    rows = catalog.merge_with_bridge(roster.get("models") or [], refresh=refresh)
    if not rows:
        return ("读取模型目录失败：上游没有返回模型。"
                "检查账号是否有效（`hermes workbuddy status`）。")
    if query:
        rows = [r for r in rows if query in r["id"].lower() or query in str(r.get("name", "")).lower()]
        if not rows:
            return f"没有匹配“{args.get('query')}”的模型。"
    overrides_path = provider_install.provider_target() / "overrides.json"
    rows = catalog.resolve(rows, overrides.load(overrides_path))
    out = ["模型 id | 名称 | 上下文 | 最大输出 | 图片 | 推理 | 积分倍率"]
    for r in sorted(rows, key=lambda x: str(x["id"])):
        out.append(" | ".join((
            r["id"],
            str(r.get("name") or r["id"]),
            str(r.get("maxInputTokens") or "?"),
            str(r.get("maxOutputTokens") or "?"),
            ("是" if r["vision"] else "否") + ("（手动）" if r["vision_manual"] else ""),
            "是" if r.get("supportsReasoning") else "否",
            str(r.get("credits") or "?"),
        )))
    return "\n".join(out)


def _set_model_vision(model_id: str, enabled: bool) -> str:
    """Turn image input on/off for one model (the WorkBuddy UI's per-model toggle)."""
    known = catalog.load()
    if model_id not in known:
        matches = [mid for mid in known if mid.startswith(model_id)]
        if len(matches) != 1:
            return f"没有唯一匹配“{model_id}”的模型，请给出完整 id。"
        model_id = matches[0]
    if not enabled and not (known[model_id].get("supportsImages")):
        return f"{model_id} 本身就不支持图片输入，无需关闭。"
    path = provider_install.provider_target() / "overrides.json"
    try:
        overrides.set_option(path, model_id, "supports_vision", enabled)
    except (OSError, ValueError) as exc:
        return f"写入覆盖失败：{exc}"
    state = "开启" if enabled else "关闭"
    return (
        f"已{state} {model_id} 的图片输入（写入 {path.name}）。\n"
        "新会话或下一次 provider 查询后生效；传 `vision: null` 可恢复上游默认。"
    )


def handle_accounts(args: dict[str, Any] | None = None) -> str:
    args = args or {}
    action = str(args.get("action") or "list").strip().lower()

    if action == "settings":
        changes = {k: bool(args[k]) for k in ("auto_switch_on_429", "auto_checkin_enabled") if k in args}
        if not changes:
            pool = upstream.accounts_view()
            settings = pool.get("settings") or {}
            return (
                f"429 自动换号：{'开' if settings.get('auto_switch_on_429') else '关'}\n"
                f"自动签到：{'开' if settings.get('auto_checkin_enabled') else '关'}\n"
                f"默认冷却：{settings.get('default_cooldown_seconds', '?')} 秒"
            )
        # `shim.save_settings` drops keys it does not know (it only accepts
        # DEFAULT_SETTINGS) and still answers `saved: True`, so the two pool switches
        # belong to `local_store`, which has a real writer for them.
        result = local_store.save_local_settings(changes)
        if not result.get("ok"):
            return f"更新设置失败：{result.get('error') or '未知原因'}"
        pretty = "，".join(f"{k}={'开' if v else '关'}" for k, v in changes.items())
        return f"已更新账号池设置：{pretty}"

    pool = upstream.accounts_view()
    if not pool.get("ok"):
        return f"读取账号池失败：{pool.get('error')}"

    accounts = pool.get("accounts") or []
    if action == "switch":
        target = str(args.get("account") or "").strip()
        if not target:
            return "请给出要切换的账号（昵称、uid 或 account id 前缀）。"
        match = next(
            (a for a in accounts
             if str(a.get("id", "")).startswith(target)
             or target.lower() in str(a.get("nickname") or "").lower()
             or target == str(a.get("uid"))),
            None,
        )
        if match is None:
            return f"没有匹配“{target}”的账号。"
        result = upstream.activate_account(str(match["id"]))
        if not result.get("ok"):
            return f"切换失败（HTTP {result.get('status')}）：{result.get('body')}"
        return f"已切换到 {match.get('nickname') or match.get('uid')}（{_region_label(match.get('backend'))}）。"

    lines = [f"账号池：{len(accounts)} 个账号"]
    for a in accounts:
        cooldowns = a.get("model_cooldowns") or []
        cooling = f"｜冷却 {len(cooldowns)} 个模型" if cooldowns else ""
        lines.append(
            f"- {'★ ' if a.get('active') else '  '}{a.get('nickname') or a.get('uid')}"
            f"（{_region_label(a.get('backend'))}）{cooling}"
        )
    settings = pool.get("settings") or {}
    lines.append(
        f"设置：429 自动换号={'开' if settings.get('auto_switch_on_429') else '关'}"
        f"｜自动签到={'开' if settings.get('auto_checkin_enabled') else '关'}"
    )
    return "\n".join(lines)


def handle_checkin(args: dict[str, Any] | None = None) -> str:
    args = args or {}
    action = str(args.get("action") or "status").strip().lower()
    if action == "checkin":
        result = upstream.checkin()
        if not result.get("ok"):
            return f"签到失败：{result.get('error')}"
        return (
            f"签到成功：今日 +{_fmt_credits(result.get('today_credit'))} 积分，"
            f"连续 {result.get('streak_days', '?')} 天，累计 {_fmt_credits(result.get('total_credits'))}。"
        )
    status = upstream.checkin_status()
    if not status.get("ok"):
        return f"读取签到状态失败：{status.get('error')}"
    week = status.get("week_progress") or []
    marks = "".join("●" if v else "○" for v in week) if isinstance(week, list) else "?"
    return (
        f"今日：{'已签到' if status.get('today_checked_in') else '未签到'}"
        f"（每日 {_fmt_credits(status.get('daily_credit'))} 积分）\n"
        f"连续：{status.get('streak_days', 0)} 天｜本周：{marks}\n"
        f"累计签到积分：{_fmt_credits(status.get('total_credits'))}"
    )


def handle_login(args: dict[str, Any] | None = None) -> str:
    args = args or {}
    backend = str(args.get("backend") or "domestic").strip().lower()
    if backend in {"cn", "china", "domestic"}:
        backend = "domestic"
    elif backend in {"intl", "international", "global"}:
        backend = "global"
    # `login` and `qr` are imported here rather than at module scope: both pull in
    # network and (for qr) image code that a status-only session never needs. The
    # earlier version referenced them without importing them at all, so this tool
    # raised NameError the first time anyone called it.
    import login
    import qr

    result = login.begin(backend)
    if not result.get("ok"):
        return f"发起登录失败（{result.get('error') or '未知原因'}）：{result.get('detail') or ''}"
    url = str(result.get("auth_url") or "")
    # `login.begin` answers an auth URL + state, not a user code: the CN flow is a
    # browser authorization, and the code in the QR is the state the poll expects.
    code = str(result.get("state") or "")
    lines = [f"已发起{_region_label(backend)}登录"]
    if url:
        lines.append(f"请在浏览器打开：{url}")
        shot = qr.login_qr(url, str(code or ""))
        if shot.get("ok"):
            lines.append(f"或用手机扫码（图：{shot['png']}）：")
            lines.append(shot["text"])
        else:
            lines.append(f"（二维码没生成：{shot.get('error')}；直接用上面的链接）")
    if code:
        lines.append(f"验证码：{code}")
    if not url and not code:
        lines.append("登录没有返回链接；重新执行 hermes workbuddy login 再试一次。")
    lines.append("登录完成后运行 `hermes workbuddy accounts` 确认账号已加入账号池。")
    return "\n".join(lines)


def handle_service(args: dict[str, Any] | None = None) -> str:
    """Start, stop or inspect the local model service.

    There is nothing to "bridge": the shim talks to the upstream directly and lives inside the host
    process. So this reports and controls that one listener.
    """
    import shim as _shim

    args = args or {}
    action = str(args.get("action") or "status").strip().lower()
    if action in {"start", "restart"}:
        if action == "restart":
            _shim.stop()
        result = _shim.start()
        prefix = "重启" if action == "restart" else "启动"
        return f"{prefix}结果：{'成功' if result.get('ok') else '失败'} — {result.get('error') or ''}".strip()
    if action == "stop":
        result = _shim.stop()
        return f"停止结果：{'已停止' if result.get('ok') else '未停止'} — {result.get('error') or ''}".strip()
    state = _shim.status()
    if not state.get("running"):
        return f"服务未运行（{state.get('base_url') or '端口未监听'}）。"
    return (f"服务运行中：{state.get('base_url')}｜端口 {state.get('port')}"
            f"｜凭据 {'已登录' if state.get('ok') else '未就绪'}")


def _export_shim_token_env() -> None:
    """Same export as the provider module, for the process that loads this plugin.

    The provider plugin and the main plugin are loaded independently, so either
    may be the first to run in a given process.
    """
    # 不要因为"已经设过"就跳过：进程可能是从应用继承来的旧值，而令牌文件才是
    # 唯一的真源。实测过这个坑——辅助调用连着 4 次 401，事件里全是 mismatch。
    try:
        token = (Path.home() / ".workbuddy2api" / "shim-token").read_text(encoding="utf-8").strip()
    except OSError:
        return
    if token:
        os.environ["WORKBUDDY_SHIM_TOKEN"] = token


_export_shim_token_env()


#: Set once a catalog repair has been attempted in this process. The repair costs an upstream
#: call, so it runs at most once — not on every session open, which would add that round trip to
#: every conversation.
_catalog_repair_done = False


def _repair_catalog_once() -> None:
    """Bring the saved catalog in line with the live roster, at most once per process.

    Upstream does this on every mount and heals a corrupt entry. Without it a model that appeared
    upstream stays invisible until someone runs the CLI by hand, because nothing in the panel ever
    re-reads the roster.

    Never raises and never blocks the shim: the catalog is a convenience, the port is the product.
    """
    global _catalog_repair_done
    if _catalog_repair_done:
        return
    _catalog_repair_done = True
    try:
        import catalog

        changed = catalog.repair()
        if changed:
            logger.info("workbuddy catalog repaired at mount: %s entries", len(changed))
    except Exception as exc:  # noqa: BLE001 - a repair failure must not stop the shim
        logger.debug("workbuddy catalog repair skipped: %s", exc)


#: Serialises `_ensure_ready`. The status→start pair is a check-then-act, and it is
#: reached from three places (`register`, `on_session_open`, `on_session_start`) that
#: the host may run on different threads. Two threads both seeing "not running"
#: would each bind a listener: the second one wins the port, the first is orphaned
#: and leaks a socket plus a daemon thread for the life of the process.
_READY_LOCK = threading.Lock()


def _ensure_ready(*, where: str = "") -> None:
    """Bring the chat shim up inside whatever process is loading this plugin.

    This is the Hermes equivalent of what the DSH plugin gets for free. There, the
    plugin is a module inside the host process: it registers routes with
    ``ctx.inject(['webServer'], …)`` and its work happens in that process's
    lifetime — nothing is "started". Here the shim is likewise an in-process
    daemon thread, so the plugin becomes self-starting exactly when a host
    process imports it.

    Called from three places on purpose: ``register()`` runs when the host loads the
    plugin, ``on_session_open`` fires when a client creates or opens a session
    (including simply opening Desktop), and ``on_session_start`` covers messaging
    surfaces that never fire open. Whichever arrives first does the work; the rest
    see a live port and return. The lock is what makes that true when two of them
    arrive at once — ``shim.start()`'s own check is not atomic with its bind.

    Never raises: a hook that throws would be a worse failure than a missing
    port, and the port has its own health probe.
    """
    try:
        import shim as _shim

        if not _shim.settings().get("enabled", True):
            return
        with _READY_LOCK:
            state = _shim.status()
            if state.get("running"):
                if where:
                    logger.debug("workbuddy shim already serving (%s) via %s",
                                 state.get("port"), where)
                return
            result = _shim.start()
        if result.get("ok"):
            logger.info("workbuddy shim started on %s (%s)", result.get("port"), where or "hook")
            _repair_catalog_once()
        else:
            logger.warning("workbuddy shim did not start (%s): %s",
                           where or "hook", result.get("error"))
    except Exception as exc:  # noqa: BLE001 - a failed shim must never block a session
        logger.warning("workbuddy shim did not start (%s): %s", where or "hook", exc)


def _on_session_open(**_kwargs: Any) -> None:
    """A client created or opened a session — get the shim serving first.

    Fires in the gateway when a client attaches to a local session, so opening
    Desktop is enough; no turn has to happen first. The shim binds before the
    first model call, which is the whole point: a session that starts with the
    port dark fails every request and looks like a WorkBuddy outage.
    """
    _ensure_ready(where="session_open")


def _on_session_start(**_kwargs: Any) -> None:
    """First agent turn. Kept as a second net for surfaces that never fire open.

    Messaging platforms (Telegram, Discord, …) do not fire ``on_session_open`` —
    their first message starts the session — so this hook still has work to do.
    """
    _ensure_ready(where="session_start")

    # 自动签到：默认关闭（plugin-settings.json 里的 auto_checkin）。
    # 放后台线程，绝不阻塞会话启动——签到失败不该影响一次对话。
    try:
        import auto_checkin

        if auto_checkin.enabled():
            import threading

            threading.Thread(target=lambda: auto_checkin.run(), daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - never block a session
        logger.debug("workbuddy auto check-in skipped: %s", exc)

    # Nothing else to start: the shim above IS the service. There is no proxy to launch, and no
    # port to poll before the first model call.


def handle_image(args: dict[str, Any] | None = None) -> str:
    """Generate one image and hand back a MEDIA: path the chat can render."""
    args = args or {}
    unknown = _unknown_arg(args, IMAGE_ARGS)
    if unknown:
        return (f"不认识的参数 {unknown!r}。可用参数：{", ".join(sorted(IMAGE_ARGS))}")
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "缺少 prompt。"
    import upstream

    result = upstream.image_generate(
        prompt,
        model=args.get("model") or None,
        size=str(args.get("size") or upstream.DEFAULT_IMAGE_SIZE),
        n=int(args.get("n") or 1),
        image=args.get("image") or None,
    )
    if not result.get("ok"):
        return f"生图失败：{result.get('error')}（模型 {result.get('model')}）"
    lines = [f"✓ {result['model']} 生成 {len(result['paths'])} 张，扣 {result.get('credits')} 积分"]
    for path in result["paths"]:
        lines.append(f"MEDIA:{path}")
    return "\n".join(lines)


#: Arguments the video tool accepts. Anything else is a caller mistake worth naming: an unknown
#: key silently ignored reads as "the option did nothing", which is worse than an error.
#: Arguments the image tool accepts. Deliberately separate from VIDEO_ARGS: the two tools take
#: different arguments, and sharing one set is what made the image handler reject its own options.
IMAGE_ARGS = frozenset({"prompt", "model", "size", "n", "image"})


VIDEO_ARGS = frozenset({
    "prompt", "model", "seconds", "resolution", "aspect_ratio",
    "enable_audio", "image_url", "negative_prompt",
})


def _video_seconds(value: Any) -> int:
    """A positive whole number of seconds, or a ValueError naming what arrived.

    `int("abc")` already raises, but with a message about a literal — the caller needs to know
    WHICH argument was wrong.
    """
    if value is None or value == "":
        import upstream

        return int(upstream.DEFAULT_VIDEO_SECONDS)
    if isinstance(value, bool):
        raise ValueError(f"seconds 必须是整数秒，收到布尔值 {value!r}")
    if isinstance(value, int):
        seconds = value
    elif isinstance(value, float) and value.is_integer():
        seconds = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        seconds = int(value.strip())
    else:
        raise ValueError(f"seconds 必须是整数秒，收到 {value!r}")
    if seconds <= 0:
        raise ValueError(f"seconds 必须大于 0，收到 {seconds}")
    return seconds


def _video_bool(value: Any, *, default: bool) -> bool:
    """A real boolean, accepting the usual spellings but never guessing from truthiness.

    `bool("false")` is True, so a caller who sends the string "false" gets the opposite of what
    they asked for. That silent inversion is the bug this exists to prevent.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
        raise ValueError(f"enable_audio 必须是布尔值，收到 {value!r}")
    if isinstance(value, int):
        return bool(value)
    raise ValueError(f"enable_audio 必须是布尔值，收到 {value!r}")


def _unknown_arg(args: dict[str, Any], allowed: frozenset[str]) -> str | None:
    """Name the first key that is not in `allowed`, or None when the call is clean."""
    for key in args:
        if key not in allowed:
            return str(key)
    return None


def _clean_video_args(args: dict[str, Any]) -> str | None:
    """Reject an unknown key. Returns the offending name, or None when the call is clean."""
    for key in args:
        if key not in VIDEO_ARGS:
            return str(key)
    return None


def handle_video(args: dict[str, Any] | None = None) -> str:
    """Submit one video job, poll it, and hand back the mp4."""
    args = args or {}
    unknown = _clean_video_args(args)
    if unknown:
        return (f"不认识的参数 {unknown!r}。"
                f"可用参数：{', '.join(sorted(VIDEO_ARGS))}")
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "缺少 prompt。"
    import upstream

    try:
        seconds = _video_seconds(args.get("seconds"))
        enable_audio = _video_bool(args.get("enable_audio"), default=True)
    except ValueError as bad:
        return f"参数错误：{bad}"
    result = upstream.video_generate(
        prompt,
        model=args.get("model") or None,
        seconds=seconds,
        resolution=args.get("resolution") or None,
        aspect_ratio=str(args.get("aspect_ratio") or upstream.DEFAULT_VIDEO_ASPECT_RATIO),
        enable_audio=enable_audio,
        image_url=args.get("image_url") or None,
        negative_prompt=str(args.get("negative_prompt") or ""),
    )
    if not result.get("ok"):
        return f"生视频失败（{result.get('stage') or '?'}）：{result.get('error')}"
    return (f"✓ {result['model']} 生成 {result.get('seconds')}s 视频，扣 {result.get('credits')} 积分"
            f"\nMEDIA:{result['path']}")


def handle_probe(args: dict[str, Any] | None = None) -> str:
    """Answer "can this model serve a request this big, right now?" with evidence."""
    args = args or {}
    model = str(args.get("model") or "").strip()
    if not model:
        return "缺少 model。"
    import upstream

    tokens = int(args.get("input_tokens") or upstream.DEFAULT_PROBE_INPUT_TOKENS)
    result = upstream.probe(model, tokens)
    if result.get("ok"):
        return f"✓ {model} 此刻可用（{tokens} 输入 token，{result['elapsed_ms']} ms）"
    line = f"✗ {model}：{result.get('outcome')} — {result.get('reason')}"
    if result.get("retry_at"):
        line += f"｜{result['retry_at']} 之后可再用"
    else:
        line += "｜上游没给恢复时间"
    return line


def _media_tools_enabled() -> dict[str, bool]:
    """Whether each spending tool should be registered.

    A read failure answers "off": an unreadable settings file must not silently enable a
    tool that bills credits. The switch lives in `shim.settings()` so the card and the
    registration path read one source.
    """
    try:
        import shim

        config = shim.settings()
        return {"image": bool(config.get("image_tool")),
                "video": bool(config.get("video_tool"))}
    except Exception:  # noqa: BLE001 - fail closed, never open
        return {"image": False, "video": False}


def register(ctx) -> None:
    """Register tools, the CLI namespace, and the autostart hooks."""
    # Bring the channel up the moment a host process loads this plugin. The DSH
    # plugin needs no such call because its module body runs in the host and its
    # routes appear with it; here the equivalent "module is live" moment is
    # register(), which Hermes calls on load. Doing it here means the shim is
    # serving even before any session opens — no client connection required.
    _ensure_ready(where="register")

    # Ship the provider half into the user model-provider directory so
    # ``--provider workbuddy`` resolves without a second install step.
    try:
        installed = provider_install.ensure_provider()
        if installed.get("changed"):
            logger.info("workbuddy provider plugin installed at %s", installed.get("path"))
    except Exception as exc:  # noqa: BLE001 - provider install must never block tool registration
        logger.warning("workbuddy provider install skipped: %s", exc)

    # Both spending tools are opt-in. Registering them unconditionally let an agent bill
    # credits on its own initiative with no way to withdraw them; upstream defaults these
    # off because an absent preference is not consent for a tool that spends money.
    media = _media_tools_enabled()
    for name, schema, handler, emoji in (
        ("workbuddy_status", _STATUS_SCHEMA, handle_status, "💳"),
        ("workbuddy_models", _MODELS_SCHEMA, handle_models, "📚"),
        ("workbuddy_accounts", _ACCOUNTS_SCHEMA, handle_accounts, "👥"),
        ("workbuddy_checkin", _CHECKIN_SCHEMA, handle_checkin, "📅"),
        ("workbuddy_login", _LOGIN_SCHEMA, handle_login, "🔑"),
        ("workbuddy_service", _SERVICE_SCHEMA, handle_service, "🔌"),
        ("workbuddy_probe", _PROBE_SCHEMA, handle_probe, "🧪"),
    ):
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler, emoji=emoji,
                          description=schema["description"])

    # Only the enabled ones are registered. Withdrawing a tool also removes it from the
    # host's list, which is the point: an agent that cannot see the tool cannot spend.
    if media["image"]:
        ctx.register_tool(name="workbuddy_image", toolset=TOOLSET, schema=_IMAGE_SCHEMA,
                          handler=handle_image, description=_IMAGE_SCHEMA["description"])
    if media["video"]:
        ctx.register_tool(name="workbuddy_video", toolset=TOOLSET, schema=_VIDEO_SCHEMA,
                          handler=handle_video, description=_VIDEO_SCHEMA["description"])

    try:
        import workbuddy_cli
        ctx.register_cli_command(
            name="workbuddy", help="WorkBuddy 桥接、账号、签到与模型",
            setup_fn=workbuddy_cli.register_cli, handler_fn=workbuddy_cli.workbuddy_command,
            description="Manage the WorkBuddy service that gives Hermes its models "
                        "(status, start/stop, models, accounts, checkin, login).")
    except Exception as exc:  # noqa: BLE001 - CLI is optional; the tools still work without it
        logger.warning("workbuddy CLI registration skipped: %s", exc)

    # Two hooks, one job. `on_session_open` fires when a client creates or opens a
    # local session (opening Desktop is enough) — the earliest moment Hermes
    # offers. `on_session_start` covers messaging surfaces, which never fire open.
    # Both call the idempotent _ensure_ready, so whichever comes first wins.
    for hook, callback in (("on_session_open", _on_session_open),
                           ("on_session_start", _on_session_start)):
        try:
            ctx.register_hook(hook, callback)
        except Exception as exc:  # noqa: BLE001 - an unknown hook on an older host
            logger.debug("workbuddy hook %s not registered: %s", hook, exc)
