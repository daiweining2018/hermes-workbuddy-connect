"""``hermes workbuddy <subcommand>`` — bridge, models, accounts, check-in, login."""

from __future__ import annotations

import argparse
import json
from typing import Any

import catalog
import qr
import overrides
import provider_install
import upstream


_SUBCOMMANDS = (
    ("status", "本地服务健康、当前账号、真实余额、签到积分与设置"),
    ("roster", "app 通道的完整模型目录（倍率、活动标签、订阅档）"),
    ("probe", "实测某模型此刻能否用（默认 25k 输入），含恢复时间"),
    ("benefits", "可领取的权益（补偿/新人礼），--claim 领取"),
    ("shim", "自建 chat 通道：start / stop / status / settings"),
    ("device", "设备身份：哪一档、发了哪些头、盐与 token 的状态"),
    ("image", "文生图（默认用目录里的文生图模型）"),
    ("video", "文生视频/图生视频（提交任务后轮询）"),
    ("start", "启动本地服务（已运行则复用）"),
    ("stop", "停止本插件启动的本地服务"),
    ("restart", "重启本地服务"),
    ("models", "列出模型、上下文与积分倍率"),
    ("accounts", "账号池列表 / 切换账号"),
    ("checkin", "查看签到状态或执行签到"),
    ("login", "发起设备登录（--backend global 为国际版）"),
    ("pool", "账号池：成员勾选、排序、批量签到/测试、隐藏（不删凭据）"),
    ("modelcfg", "逐模型设置：启用、上下文预算、默认推理档、图片输入、off 档"),
    ("growth", "成长中心：连签档位、今日活跃（手动兑换 / 点亮）"),
    ("doctor", "诊断：端口、账号目录、本地服务健康"),
    ("acl", "凭据目录权限：只留当前账号可读，--apply 才动手"),
    ("gateway", "国内网关主机：允许名单内切换，绕开被 SNI 过滤的主机"),
    ("transfer", "账号导入/导出（同门文件格式，预览脱敏）"),
    ("credentials", "自有凭据：种入、续期、查看（不依赖外部进程）"),
    ("diag", "诊断：markup 统计、上下文救援、渠道续接开关"),
)


import local_store

def register_cli(subparser: argparse.ArgumentParser) -> None:
    subs = subparser.add_subparsers(dest="workbuddy_command")
    parsers = {name: subs.add_parser(name, help=help_) for name, help_ in _SUBCOMMANDS}
    parsers["diag"].add_argument("--days", type=float, default=7.0, help="统计窗口（天）")
    parsers["diag"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["credentials"].add_argument("--seed", action="store_true", help="从桌面端已解密的账号文件导入一次")
    parsers["credentials"].add_argument("--refresh", action="store_true", help="立刻续期所有账号")
    parsers["credentials"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["transfer"].add_argument("--export", metavar="PATH", default=None, help="导出到文件（含活凭据）")
    parsers["transfer"].add_argument("--import", dest="import_path", metavar="PATH", default=None, help="从文件导入")
    parsers["transfer"].add_argument("--preview", action="store_true", help="只预览，不写入（默认行为）")
    parsers["transfer"].add_argument("--apply", dest="apply_import", action="store_true", help="真的写入")
    parsers["transfer"].add_argument("--indexes", metavar="LIST", default=None, help="只导入第几项，逗号分隔，从 0 起")
    parsers["transfer"].add_argument("--region", choices=("cn", "global"), default="cn", help="导入到哪个区域")
    parsers["transfer"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["gateway"].add_argument("--set", metavar="HOST", default=None, help="切到某个主机（须在允许名单内）")
    parsers["gateway"].add_argument("--reset", action="store_true", help="清除覆盖，回到默认")
    parsers["gateway"].add_argument("--probe", action="store_true", help="逐个探测允许名单里的主机")
    parsers["gateway"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["acl"].add_argument("--apply", action="store_true", help="真的改权限（默认只看）")
    parsers["acl"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["models"].add_argument("query", nargs="?", default=None, help="按 id 或名称过滤")
    parsers["models"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["models"].add_argument("--refresh", action="store_true",
                                   help="用实时名册修复保存的模型目录")
    parsers["models"].add_argument("--vision", metavar="MODEL=on|off", default=None,
                                   help="开关某个模型的图片输入，例如 --vision kimi-k3-1=off")
    parsers["accounts"].add_argument("account", nargs="?", default=None, help="切换到这个账号（昵称/uid/id 前缀）")
    parsers["accounts"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["checkin"].add_argument("--auto", choices=("on", "off"), default=None,
                                    help="开关自动签到（默认关闭）")
    parsers["checkin"].add_argument("--auto-run", dest="auto_run", action="store_true",
                                    help="立刻按自动签到的规则跑一次")
    parsers["checkin"].add_argument("--run", action="store_true", help="执行签到（默认只看状态）")
    parsers["login"].add_argument("--backend", default="domestic", choices=("domestic", "global"))
    parsers["login"].add_argument("--timeout", type=float, default=300.0, help="等待授权的秒数（默认 300）")
    parsers["login"].add_argument("--no-wait", action="store_true", help="只给链接，不等待授权")
    parsers["status"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["roster"].add_argument("query", nargs="?", default=None, help="按 id 或名称过滤")
    parsers["roster"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["roster"].add_argument("--refresh", action="store_true", help="绕过 10 分钟缓存")
    parsers["probe"].add_argument("model", help="模型 id，例如 glm-5.2")
    parsers["probe"].add_argument("--tokens", type=int, default=None,
                                  help="输入 token 数（10000/20000/30000/50000/100000，默认 25000）")
    parsers["probe"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["benefits"].add_argument("--claim", default=None, choices=("compensation", "gift"),
                                     help="领取某个活动")
    parsers["benefits"].add_argument("--refresh", action="store_true", help="绕过 30 分钟缓存")
    parsers["device"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["shim"].add_argument("action", nargs="?", default="status",
                                 choices=("status", "start", "stop", "settings", "stats"),
                                 help="status（默认）/ start / stop / settings")
    parsers["shim"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["shim"].add_argument("--days", type=int, default=7, help="stats 统计天数（默认 7）")
    parsers["shim"].add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                                 help="settings 时改一个开关，例如 --set channel_rewrite=false")
    parsers["image"].add_argument("prompt", help="画面描述")
    parsers["image"].add_argument("--model", default=None, help="生图模型 id")
    parsers["image"].add_argument("--size", default=None, help="尺寸，默认 1024x1024")
    parsers["video"].add_argument("prompt", help="画面/动作描述")
    parsers["video"].add_argument("--model", default=None, help="视频模型 id")
    parsers["video"].add_argument("--seconds", type=int, default=None, help="时长秒数，默认 5")
    parsers["video"].add_argument("--aspect-ratio", default=None, help="16:9 / 9:16 / 1:1")
    parsers["video"].add_argument("--image-url", default=None, help="图生视频的首帧图片 URL")
    parsers["pool"].add_argument("pool_action", nargs="?", default="status",
                                 choices=("status", "members", "order", "enabled",
                                          "checkin", "probe", "hide", "unhide", "suggest"),
                                 help="status（默认）/ members / order / enabled / checkin / probe / hide / unhide")
    parsers["pool"].add_argument("--ids", default=None, help="账号 id 列表，逗号分隔（空 = 全部成员）")
    parsers["pool"].add_argument("--order", default=None,
                                 choices=("available", "expiring", "credits", "newest"))
    parsers["pool"].add_argument("--on", action="store_true", help="enabled 时打开")
    parsers["pool"].add_argument("--model", default=None, help="probe 时的模型 id")
    parsers["pool"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["modelcfg"].add_argument("modelcfg_action", nargs="?", default="show",
                                     choices=("show", "set", "reset"))
    parsers["modelcfg"].add_argument("--model", default=None, help="模型 id")
    parsers["modelcfg"].add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                                     help="context_window=100000 / default_reasoning=high / vision=false / enabled=false")
    parsers["modelcfg"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["growth"].add_argument("growth_action", nargs="?", default="status",
                                   choices=("status", "redeem", "activity"),
                                   help="status（默认，只读）/ redeem 兑换可兑档位 / activity 点亮今日活跃")
    parsers["growth"].add_argument("--ids", default=None, help="账号 id 列表，逗号分隔（空 = 全部成员）")
    parsers["growth"].add_argument("--upstream", action="store_true",
                                   help="status 时真去上游读（每个账号 2 次 GET）")
    parsers["growth"].add_argument("--json", action="store_true", help="输出 JSON")
    parsers["doctor"].add_argument("--json", action="store_true", help="输出 JSON")
    subparser.set_defaults(workbuddy_command=None)


def _print(text: str) -> None:
    print(text)


def _shim_state() -> dict[str, Any]:
    """What the local service is doing, or why it is not up.

    `shim.status()` is the single source of truth: it answers from this process
    when it owns the listener and by probing the port otherwise, so a newly
    started CLI process does not report a running shim as down.
    """
    import shim  # noqa: PLC0415 - only the status/start/stop verbs need it

    try:
        return shim.status()
    except Exception as exc:  # noqa: BLE001 - a status read must not crash the CLI
        return {"ok": False, "running": False, "error": f"{type(exc).__name__}: {exc}",
                "base_url": None, "port": None, "models": 0}


def _set_vision(spec: str) -> int:
    """``--vision model=on|off`` — same override the tool writes."""
    if "=" not in spec:
        _print("格式：--vision <模型id>=on|off，例如 --vision kimi-k3-1=off")
        return 2
    model_id, _, raw = spec.partition("=")
    model_id = model_id.strip()
    enabled = raw.strip().lower() in {"on", "1", "true", "yes", "开"}
    known = catalog.load()
    if model_id not in known:
        matches = [mid for mid in known if mid.startswith(model_id)]
        if len(matches) != 1:
            _print(f"没有唯一匹配“{model_id}”的模型。")
            return 1
        model_id = matches[0]
    path = provider_install.provider_target() / "overrides.json"
    try:
        overrides.set_option(path, model_id, "supports_vision", enabled)
    except (OSError, ValueError) as exc:
        _print(f"写入覆盖失败：{exc}")
        return 1
    _print(f"✓ {model_id} 图片输入已{'开启' if enabled else '关闭'}（{path}）")
    return 0


# ---------------------------------------------------------------- growth

def _growth_cmd(args: argparse.Namespace) -> int:
    """成长中心。默认只读；写操作必须显式给 redeem / activity。"""
    import growth as growth_mod

    action = getattr(args, "growth_action", "status") or "status"
    ids = [part.strip() for part in (getattr(args, "ids", None) or "").split(",") if part.strip()]

    if action == "status":
        payload = growth_mod.summary(ids, with_upstream=bool(getattr(args, "upstream", False)))
        if getattr(args, "json", False):
            _print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if not payload["accounts"]:
            _print("账号池里还没有成员。先 `hermes workbuddy pool members --ids <id>` 勾一个。")
            return 0
        if not payload["with_upstream"]:
            _print("（只读本地；加 --upstream 才去上游读连签与热力墙）")
        for row in payload["accounts"]:
            if not payload["with_upstream"]:
                _print(f"· {row['name']}")
                continue
            active = "活跃" if row.get("active_today") else "未活跃"
            if row.get("streak_error"):
                _print(f"· {row['name']}｜读取失败：{row['streak_error']}")
                continue
            available = row.get("available") or []
            claimable = f"可兑 {', '.join(available)}" if available else "暂无可兑档位"
            _print(f"· {row['name']}｜连签 {row.get('days', 0)} 天｜今日{active}｜{claimable}")
        return 0

    rows = growth_mod.redeem_all(ids) if action == "redeem" else growth_mod.activate_all(ids)
    if getattr(args, "json", False):
        _print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        _print("账号池里还没有成员。")
        return 0
    marks = {"done": "✓", "activated": "✓", "skipped": "–", "already_active": "–", "failed": "✗"}
    for row in rows:
        _print(f"{marks.get(row['status'], '?')} {row['name']}｜{row['message']}")
    failed = [row for row in rows if row["status"] == "failed"]
    if failed:
        _print(f"\n{len(failed)} 个账号失败；其余照常处理，重跑不会重复写入。")
        return 1
    return 0


# ---------------------------------------------------------------- pool / modelcfg

def _pool_cmd(args: argparse.Namespace) -> int:
    import pool as pool_mod  # local alias: `pool` is a variable name in this file

    action = getattr(args, "pool_action", "status") or "status"
    ids = [part.strip() for part in (getattr(args, "ids", None) or "").split(",") if part.strip()]

    if action == "members":
        pool_mod.set_members(ids)
    elif action == "order":
        pool_mod.set_order(getattr(args, "order", "") or "")
    elif action == "enabled":
        pool_mod.set_enabled(bool(getattr(args, "on", False)))
    elif action == "hide":
        for account_id in ids:
            pool_mod.hide(account_id)
    elif action == "unhide":
        for account_id in ids:
            pool_mod.unhide(account_id)
    elif action == "checkin":
        data = pool_mod.batch_checkin(ids)
        if getattr(args, "json", False):
            _print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        for row in data.get("rows") or []:
            _print(f"{row.get('name') or row.get('account_id')}：{row.get('status')}"
                   f"{'｜' + str(row.get('detail')) if row.get('detail') else ''}")
        return 0
    elif action == "probe":
        # Omitting --model is allowed: the pool picks the region's free (x0) model, so a
        # test does not silently charge for 25k tokens per account.
        model = (getattr(args, "model", None) or "").strip()
        data = pool_mod.batch_probe(ids, model)
        if not data.get("ok") and data.get("refused"):
            _print(data.get("message") or "无法开始测试")
            return 2
        if getattr(args, "json", False):
            _print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        for row in data.get("rows") or []:
            mark = "可用" if row.get("ok") else "不可用"
            _print(f"{row.get('name') or row.get('account_id')}：{mark}"
                   f"{'｜' + str(row.get('detail')) if row.get('detail') else ''}")
        return 0

    if action == "suggest":
        data = pool_mod.suggest()
        if getattr(args, "json", False):
            _print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        for row in data.get("failed") or []:
            _print(f"不可用：{row.get('name')}（{row.get('detail')}）")
        chosen = data.get("suggest")
        _print(f"建议切到：{chosen['name']}（{chosen.get('reason')}）" if chosen else f"建议：{data.get('reason')}")
        return 0

    data = pool_mod.summary(with_credits=True)
    if getattr(args, "json", False):
        _print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    state = data.get("state") or {}
    _print(f"账号池：{'启用' if state.get('enabled') else '停用'}"
           f"｜排序：{state.get('order')}｜成员 {len(state.get('members') or [])} 个")
    for account in data.get("accounts") or []:
        flags = []
        if account.get("active"):
            flags.append("当前")
        if account.get("member"):
            flags.append("成员")
        if account.get("enterprise"):
            flags.append("企业版")
        if account.get("hidden"):
            flags.append("已隐藏")
        caps = account.get("capabilities") or {}
        if caps.get("checkin") is False:
            flags.append("不签到")
        _print(f"  {account.get('name') or account.get('id')}｜"
               f"{_fmt_credits(account)}"
               f"{'｜' + '、'.join(flags) if flags else ''}")
    if data.get("hidden"):
        _print(f"已隐藏：{len(data['hidden'])} 个（凭据仍在，桌面 App 登录不受影响）")
    return 0


def _modelcfg_cmd(args: argparse.Namespace) -> int:
    import model_settings

    action = getattr(args, "modelcfg_action", "show") or "show"
    model = (getattr(args, "model", None) or "").strip() or None

    if action == "reset":
        model_settings.reset()
        provider_install.sync_model_settings()
    elif action == "set":
        if not model:
            _print("需要 --model")
            return 2
        patch: dict[str, Any] = {}
        for item in getattr(args, "set", []) or []:
            if "=" not in item:
                _print(f"忽略无法解析的 {item!r}（要 KEY=VALUE）")
                continue
            key, value = item.split("=", 1)
            patch[key.strip()] = _coerce(value.strip())
        model_settings.save({model: patch})
        provider_install.sync_model_settings()

    data = model_settings.summary()
    if getattr(args, "json", False):
        _print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    rows = data.get("models") or {}
    if model:
        rows = {model: rows.get(model, {})}
    else:
        # Only what the user actually set: dumping all 58 models by default is a
        # wall of "default" nobody reads.
        explicit = set(model_settings.load())
        rows = {key: value for key, value in rows.items() if key in explicit}
    if not rows:
        _print("还没有逐模型设置（默认全部启用、无预算覆盖）")
    for model_id, values in sorted(rows.items()):
        bits = [f"{k}={v}" for k, v in (values or {}).items() if v is not None]
        _print(f"{model_id}：{'，'.join(bits) if bits else '默认'}")
    if data.get("off_refused"):
        _print(f"不接受 off 档位（不可改）：{len(data['off_refused'])} 个模型")
    return 0


def _fmt_credits(account: dict[str, Any]) -> str:
    """The ledger key is ``live_remaining``; an unknown balance says so instead of 0."""
    value = account.get("live_remaining")
    if value is None:
        return "积分未知"
    return f"{value:g} 积分"


def _coerce(value: str) -> Any:
    """CLI values arrive as strings; the store wants real types."""
    if value.lower() in ("true", "on", "yes"):
        return True
    if value.lower() in ("false", "off", "no"):
        return False
    if value.lower() in ("null", "none", ""):
        return None
    try:
        return int(value)
    except ValueError:
        return value


def workbuddy_command(args: argparse.Namespace) -> int:
    cmd = getattr(args, "workbuddy_command", None)
    if not cmd:
        _print("用法：hermes workbuddy {status|start|stop|restart|models|accounts|checkin|login|doctor}")
        return 0

    if cmd == "pool":
        return _pool_cmd(args)
    if cmd == "growth":
        return _growth_cmd(args)
    if cmd == "modelcfg":
        return _modelcfg_cmd(args)

    if cmd == "status":
        import upstream as _upstream  # noqa: PLC0415 - resolve at call time

        # Everything here reads the credential store and the shim directly. The
        # bridge that used to mirror this state is gone; reporting it as "not
        # running" would describe a process that no longer exists.
        state = _shim_state()
        pool = _upstream.accounts_view()
        checkin = _upstream.checkin_status()
        if getattr(args, "json", False):
            _print(json.dumps({"shim": state, "accounts": pool, "checkin": checkin},
                              ensure_ascii=False, indent=2))
            return 0
        _print(f"本地服务：{'运行中' if state.get('running') else '未运行（模型请求会自动拉起）'}"
               f"（{state.get('base_url')}）")
        if state.get("running"):
            # `shim.status()` reports the listener, not the roster — counting
            # `state["models"]` printed "None 个" because the key was never there.
            try:
                # Aliased on purpose: a plain `import catalog` here would make
                # `catalog` a local name for the whole function and shadow the
                # module-level import the models branch relies on.
                import catalog as _catalog

                model_count = len(_catalog.chat_models())
            except Exception:  # noqa: BLE001 - a count must not break the status line
                model_count = "?"
            _print(f"端口：{state.get('port')}｜模型：{model_count} 个")
        if pool.get("ok"):
            active = next((a for a in pool.get("accounts") or [] if a.get("active")), None)
            _print(f"当前账号：{(active or {}).get('nickname', '?')}"
                   f"（共 {len(pool.get('accounts') or [])} 个）")
            settings = pool.get("settings") or {}
            _print(f"429 自动换号：{settings.get('auto_switch_on_429')}"
                   f"｜自动签到：{settings.get('auto_checkin_enabled')}")
        balances = _upstream.credit_balances()
        if balances.get("ok"):
            active_id = (active or {}).get("id") if pool.get("ok") else None
            mine = next((r for r in balances.get("accounts") or [] if r.get("id") == active_id), None)
            if mine and mine.get("ok"):
                _print(f"余额：{mine.get('live_remaining')}"
                       f"（全部账号合计 {balances.get('total_remaining')}）")
            for row in balances.get("accounts") or []:
                if row.get("ok"):
                    _print(f"  · {row.get('nickname')}：{row.get('live_remaining')}"
                           f"{'（当前）' if row.get('active') else ''}")
                else:
                    _print(f"  · {row.get('nickname')}：读取失败 —— {row.get('error')}")
        if checkin.get("ok"):
            _print(f"签到：{'已签' if checkin.get('today_checked_in') else '未签'}"
                   f"｜连续 {checkin.get('streak_days')} 天｜签到积分 {checkin.get('total_credits')}")
        return 0

    if cmd in {"start", "restart"}:
        import shim  # noqa: PLC0415 - only these verbs need it

        if cmd == "restart":
            shim.stop()
        result = shim.start()
        if result.get("ok"):
            _print(f"✓ 本地服务已在 127.0.0.1:{result.get('port')} 上监听"
                   f"{'（本就要重启）' if result.get('already') else ''}")
            return 0
        _print(f"✗ 启动失败：{result.get('error')}")
        return 1

    if cmd == "stop":
        import shim  # noqa: PLC0415

        result = shim.stop()
        # The shim is an in-process daemon thread: a fresh CLI process owns no
        # server, so "already stopped" is the honest answer rather than a failure.
        _print("· 本地服务不在这个进程里运行（模型请求会自动拉起，无需手动启动）"
               if result.get("already") else "✓ 本地服务已停止")
        return 0

    if cmd == "models":
        vision_arg = getattr(args, "vision", None)
        if vision_arg:
            return _set_vision(vision_arg)
        if getattr(args, "refresh", False):
            # 用实时名册修复保存的目录（上游 issue #114/#115），并说清改了什么。
            repaired = catalog.repair()
            if not repaired.get("ok"):
                _print(f"修复目录失败：{repaired.get('error')}")
            else:
                _print(f"目录已对齐实时名册：{repaired['total']} 个模型，"
                       f"新增 {repaired['added_count']}、下架 {repaired['removed_count']}")
                if repaired.get("added"):
                    _print("  新增：" + "、".join(repaired["added"][:6]))
                if repaired.get("removed"):
                    _print("  下架：" + "、".join(repaired["removed"][:6]))
        import upstream as _upstream

        roster = _upstream.roster()
        rows = catalog.merge_with_bridge(roster.get("models") or [])
        if not rows:
            _print("读取模型失败：拿不到实时名册。")
            return 1
        if getattr(args, "query", None):
            q = args.query.lower()
            rows = [r for r in rows if q in r["id"].lower() or q in str(r.get("name", "")).lower()]
        if getattr(args, "json", False):
            _print(json.dumps(rows, ensure_ascii=False, indent=2))
            return 0
        rows = catalog.resolve(rows, overrides.load(provider_install.provider_target() / "overrides.json"))
        for r in sorted(rows, key=lambda x: x["id"]):
            _print(f"{r['id']:<24} {str(r.get('name') or ''):<22} "
                   f"ctx={r.get('maxInputTokens', '?')} out={r.get('maxOutputTokens', '?')} "
                   f"img={'y' if r['vision'] else 'n'}{'(manual)' if r['vision_manual'] else ''} "
                   f"{r.get('credits', '')}")
        return 0

    if cmd == "accounts":
        pool = upstream.accounts_view()
        if not pool.get("ok"):
            _print(f"读取账号池失败：{pool.get('error')}")
            return 1
        target = getattr(args, "account", None)
        if target:
            accounts = pool.get("accounts") or []
            match = next((a for a in accounts
                          if str(a.get("id", "")).startswith(target)
                          or target.lower() in str(a.get("nickname") or "").lower()
                          or target == str(a.get("uid"))), None)
            if not match:
                _print(f"没有匹配“{target}”的账号。")
                return 1
            result = upstream.activate_account(str(match["id"]))
            _print(f"{'✓' if result.get('ok') else '✗'} 已切换到 {match.get('nickname') or match.get('uid')}")
            return 0 if result.get("ok") else 1
        if getattr(args, "json", False):
            _print(json.dumps(pool, ensure_ascii=False, indent=2))
            return 0
        for a in pool.get("accounts") or []:
            _print(f"{'*' if a.get('active') else ' '} {a.get('nickname') or a.get('uid')}"
                   f"  [{a.get('backend')}]  {a.get('id', '')[:16]}…")
        return 0

    if cmd == "checkin":
        auto = getattr(args, "auto", None)
        if auto is not None:
            import auto_checkin

            result = auto_checkin.set_enabled(auto == "on")
            if not result.get("ok"):
                _print(f"✗ {result.get('error')}")
                return 1
            _print(f"自动签到：{'已开启' if auto == 'on' else '已关闭'}"
                   f"（企业/教育账号即使开启也会跳过）")
            return 0
        if getattr(args, "auto_run", False):
            import auto_checkin

            result = auto_checkin.run(force=True)
            if not result.get("ok"):
                _print(f"✗ 自动签到失败：{result.get('error')}")
                return 1
            _print(f"✓ 自动签到：{result.get('skipped') or ('+%s 积分，连续 %s 天' % (result.get('today_credit'), result.get('streak_days')))}")
            return 0
        if getattr(args, "run", False):
            result = upstream.checkin()
            _print(f"{'✓ 签到成功' if result.get('ok') else '✗ 签到失败'}："
                   f"{result.get('error') or f'+{result.get('today_credit')} 签到积分，连续 {result.get('streak_days')} 天'}")
            return 0 if result.get("ok") else 1
        status = upstream.checkin_status()
        if not status.get("ok"):
            _print(f"读取签到状态失败：{status.get('error')}")
            return 1
        _print(f"今日：{'已签' if status.get('today_checked_in') else '未签'}"
               f"｜连续 {status.get('streak_days')} 天｜累计 {status.get('total_credits')}")
        return 0

    if cmd == "login":
        import login as login_mod

        backend = getattr(args, "backend", "domestic")
        started = login_mod.begin(backend)
        if not started.get("ok"):
            # There is no bridge to fall back to anymore: the device flow in
            # `login.py` is the only sign-in path, so its error is the answer.
            _print(f"✗ 发起登录失败：{started.get('error')}（{started.get('detail') or ''}）")
            return 1
        url = started["auth_url"]
        _print("在浏览器里打开这个链接并确认登录：")
        _print(f"  {url}")
        shot = qr.login_qr(url, "")
        if shot.get("ok"):
            _print("")
            _print(shot["text"])
            _print(f"二维码已存：{shot['png']}")
        else:
            _print(f"（二维码没生成：{shot.get('error')}；直接用上面的链接）")

        if getattr(args, "no_wait", False):
            _print("已跳过等待；浏览器确认后可用 `hermes workbuddy credentials` 查看账号。")
            return 0

        timeout = float(getattr(args, "timeout", 300.0) or 300.0)
        _print(f"等待授权中（最多 {int(timeout)} 秒，Ctrl+C 可中断）…")
        finished = login_mod.wait(started["state"], backend, timeout=timeout)
        if not finished.get("ok"):
            _print(f"✗ {finished.get('error')}")
            return 1
        saved = login_mod.save(backend, finished["auth"], finished["account"])
        if not saved.get("ok"):
            _print(f"✗ {saved.get('error')}")
            return 1
        _print(f"✓ 登录成功：{saved.get('nickname') or saved.get('id')}"
               f"（{saved.get('backend')}，自有凭据共 {saved.get('count')} 个）")
        return 0

    if cmd == "roster":
        data = upstream.roster(refresh=getattr(args, "refresh", False))
        if not data.get("ok"):
            _print(f"读取模型目录失败：{data.get('error')}")
            return 1
        if getattr(args, "json", False):
            _print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        query = (getattr(args, "query", None) or "").lower()
        rows = data["models"]
        if query:
            rows = [r for r in rows if query in r["id"].lower() or query in r["name"].lower()]
        for r in sorted(rows, key=lambda x: (not x.get("new"), x["vendor"], x["id"])):
            badges = " ".join(f"[{p['label']}]" for p in r["promotions"])
            tier = f"[{r['tier']['label']}]" if r.get("tier") else ""
            fresh = "★ " if r.get("new") else "  "
            _print(f"{fresh}{r['id']:<28} {r['name']:<12} ctx={r['context'] or '?':<8} "
                   f"{r['credits'] or '':<7} {'img' if r['supports_images'] else '   '} "
                   f"{badges}{tier}")
        _print("")
        _print(f"{data['count']} 个模型（app 通道，来源 {data.get('host')}）")
        try:
            import roster_seen

            line = roster_seen.summary(rows)
            if line:
                _print(line)
        except Exception:  # noqa: BLE001 - the footer is a nicety, not the roster
            pass
        return 0

    if cmd == "diag":
        import channel_continue
        import markup_diagnosis

        days = float(getattr(args, "days", 7) or 7)
        result = markup_diagnosis.report(days=days)
        if getattr(args, "json", False):
            _print(json.dumps({
                "markup": result,
                "channel_continue": channel_continue.enabled(),
                "rescue_available": True,
            }, ensure_ascii=False, indent=2))
            return 0
        _print(markup_diagnosis.describe(result))
        if result.get("reasons"):
            _print("拒绝原因：" + "，".join(f"{k}×{v}" for k, v in result["reasons"].items()))
        if result.get("by_model"):
            _print("按模型：" + "，".join(f"{k}×{v}" for k, v in result["by_model"].items()))
        _print("上下文救援：已启用（只在确认溢出时丢最旧消息，一轮一次）")
        _print(f"渠道续接：{'已开启' if channel_continue.enabled() else '未开启'}（默认关闭）")
        return 0

    if cmd == "credentials":
        import credentials
        import time as _time

        if getattr(args, "seed", False):
            result = credentials.seed()
            if not result.get("ok"):
                _print(f"✗ {result.get('reason')}")
                return 1
            _print(f"✓ 已导入 {result['seeded']} 个账号 → {result.get('path')}")
            return 0

        if getattr(args, "refresh", False):
            entries = credentials.load()
            if not entries:
                _print("还没有自有凭据，先跑 `hermes workbuddy credentials --seed`")
                return 2
            ok = 0
            for entry in entries:
                if credentials.refresh_and_save(entry):
                    ok += 1
                else:
                    _print(f"  ✗ {entry.get('id')}：{entry.get('last_error')}")
            _print(f"续期成功 {ok}/{len(entries)}")
            return 0 if ok else 1

        entries = credentials.load()
        if getattr(args, "json", False):
            safe = [
                {
                    "id": entry.get("id"),
                    "backend": entry.get("backend"),
                    "expiresAt": (entry.get("auth") or {}).get("expiresAt"),
                    "refreshed_at": entry.get("refreshed_at"),
                    "last_error": entry.get("last_error"),
                }
                for entry in entries
            ]
            _print(json.dumps({"accounts": safe, "summary": credentials.describe()},
                              ensure_ascii=False, indent=2))
            return 0
        _print(credentials.describe())
        for entry in entries:
            expires = (entry.get("auth") or {}).get("expiresAt") or 0
            when = _time.strftime("%m-%d %H:%M", _time.localtime(expires)) if expires else "未知"
            mark = "✗" if entry.get("last_error") else "✓"
            _print(f"  {mark} {entry.get('id'):<14} {entry.get('backend'):<9} 到期 {when}")
        return 0

    if cmd == "transfer":
        import transfer
        from pathlib import Path as _Path

        if getattr(args, "export", None):
            result = transfer.export_to(_Path(args.export))
            if getattr(args, "json", False):
                _print(json.dumps({k: v for k, v in result.items() if k != "records"}, ensure_ascii=False, indent=2))
                return 0 if result.get("ok") else 1
            if not result.get("ok"):
                _print(f"✗ {result.get('error')}")
                return 1
            _print(f"✓ 已导出 {result['count']} 个账号到 {result['path']}")
            _print("这个文件里是活凭据：别提交、别贴群；权限已尽量收紧。")
            return 0

        if getattr(args, "import_path", None):
            path = _Path(args.import_path)
            indexes = None
            if getattr(args, "indexes", None):
                try:
                    indexes = [int(part) for part in args.indexes.split(",") if part.strip() != ""]
                except ValueError:
                    _print("✗ --indexes 只接受逗号分隔的数字，例如 0,2")
                    return 2
            if getattr(args, "preview", False) or not getattr(args, "apply_import", True):
                try:
                    info = transfer.preview_transfer_file(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    _print(f"✗ {exc}")
                    return 1
                if getattr(args, "json", False):
                    _print(json.dumps(info, ensure_ascii=False, indent=2))
                    return 0
                _print(f"{info['total']} 项（预览，未写入）：")
                for row in info["accounts"]:
                    token = "有 token" if row["hasToken"] else "无 token（会跳过）"
                    _print(f"  [{row['index']}] {row['nickname'] or '?'}  {row['uid'] or '?'}  {token}")
                _print("确认后加 --apply 写入。")
                return 0
            result = transfer.import_from(path, indexes, region=args.region)
            if getattr(args, "json", False):
                _print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result.get("ok") else 1
            _print(f"导入 {result['imported']} 个，跳过 {result['skipped']} 个（区域 {args.region}）")
            for key, reason in list((result.get("reasons") or {}).items())[:5]:
                _print(f"  跳过 {key}：{reason}")
            if result.get("failed"):
                for item in result["failed"][:3]:
                    _print(f"  ✗ 写入失败 {item['id']}：{item['error']}")
            if result.get("ok"):
                _print(f"✓ 已回读确认 {result['verified']} 个文件")
            _print(result.get("note") or "")
            return 0 if result.get("ok") else 1

        _print("用法：hermes workbuddy transfer --export <文件> | --import <文件> [--preview|--apply]")
        return 2

    if cmd == "gateway":
        import cn_gateway

        if getattr(args, "reset", False):
            result = cn_gateway.save_override("")
            _print(f"已回到默认网关：{result.get('base')}")
            return 0
        if getattr(args, "set", None):
            result = cn_gateway.save_override(args.set)
            if not result.get("ok"):
                reason = {"malformed": "不是合法 URL", "insecure": "不是 https",
                          "unknown-host": "不在允许名单里", "unwritable": "写不进去"}.get(
                    result.get("reason", ""), "被拒绝")
                _print(f"✗ {reason}：{args.set}")
                _print("允许的主机按可注册域算：" + "、".join(cn_gateway.ALLOWED_CN_DOMAINS))
                return 2
            _print(f"✓ 网关已切到 {result['base']}（配置文件 {result.get('path')}）")
            _print("新会话生效；当前会话仍用启动时的地址。")
            return 0
        if getattr(args, "probe", False):
            for host in cn_gateway.candidates():
                item = cn_gateway.probe(host)
                mark = "✓" if item["ok"] else "✗"
                _print(f"{mark} {host}  {item.get('status') or item.get('detail')}")
            return 0
        _print(cn_gateway.describe())
        _print("候选顺序：" + " → ".join(cn_gateway.candidates()))
        return 0

    if cmd == "acl":
        import acl

        if not getattr(args, "apply", False):
            found = acl.targets()
            _print(f"{len(found)} 个凭据文件（含目录）。只检查，不改动。")
            _print("加上 --apply 收紧到当前账号。")
            return 0
        result = acl.harden_tree()
        if getattr(args, "json", False):
            _print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1
        _print(f"已处理 {len(result.get('changed') or [])} 项")
        if result.get("failures"):
            for item in result["failures"][:5]:
                _print(f"✗ {item.get('path')}：{str(item.get('output'))[:120]}")
        if result.get("broad_left"):
            _print(f"仍有 {len(result['broad_left'])} 条宽泛授权：")
            for line in result["broad_left"][:5]:
                _print(f"  {line}")
        else:
            _print("✓ 现在只有当前账号能读")
        return 0 if result.get("ok") else 1

    if cmd == "probe":
        model = getattr(args, "model", None)
        if not model:
            _print("用法：hermes workbuddy probe <model-id> [--tokens 25000]")
            return 2
        tokens = getattr(args, "tokens", None) or upstream.DEFAULT_PROBE_INPUT_TOKENS
        _print(f"正在用 {tokens} 输入 token 实测 {model} …（会消耗积分）")
        result = upstream.probe(model, tokens)
        if getattr(args, "json", False):
            _print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if result.get("ok"):
            _print(f"✓ 可用（{result['elapsed_ms']} ms）")
            return 0
        line = f"✗ {result.get('outcome')}：{result.get('reason')}"
        if result.get("retry_at"):
            line += f"｜{result['retry_at']} 之后可再用"
        else:
            line += "｜上游没给恢复时间"
        _print(line)
        return 1

    if cmd == "benefits":
        data = upstream.benefits(refresh=getattr(args, "refresh", False))
        if not data.get("ok"):
            _print(f"读取权益失败：{data.get('error')}")
            return 1
        claim = getattr(args, "claim", None)
        if claim:
            result = upstream.claim_benefit(claim)
            _print(f"{'✓ 已领取' if result.get('ok') else '✗ 领取失败'}：{result.get('message') or ''}")
            return 0 if result.get("ok") else 1
        found = False
        for row in data["accounts"]:
            for item in row.get("items") or []:
                if item.get("state") != "claimable":
                    continue
                found = True
                left = f"{item['days_left']} 天后结束" if item.get("days_left") is not None else "无截止"
                _print(f"{'*' if row.get('active') else ' '} {row.get('nickname')}："
                       f"{item['title']} +{item['credits']:g} 积分｜{left}"
                       f"{'（即将到期）' if item.get('urgent') else ''}")
        if not found:
            _print("没有可领取的权益。")
        return 0

    if cmd == "device":
        import device

        state = device.status()
        if getattr(args, "json", False):
            _print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        tier = {"token": "真实档（X-Device-Token）", "virtual": "虚拟档（派生 id）",
                "none": "不发设备头"}.get(state["tier"], state["tier"])
        _print(f"档位：{tier}")
        _print(f"出站头：{', '.join(state['on_wire']) or '—'}")
        _print(f"盐：{state['salt'].get('state')}｜{state['salt'].get('path', '—')}")
        if state["salt"].get("reason"):
            _print(f"  {state['salt']['reason']}")
        _print(f"token：{state['token'].get('state')}｜{state['token'].get('path') or '—'}")
        if state.get("action"):
            _print(f"下一步：{state['action']}")
        if state["token"].get("ageMs") is not None:
            _print(f"  文件年龄 {state['token']['ageMs'] // 1000}s")
        if state["detail"].get("note"):
            _print(f"  {state['detail']['note']}")
        return 0

    if cmd == "shim":
        import shim

        if args.action == "start":
            result = shim.start()
            if not result.get("ok"):
                _print(f"✗ 起不来：{result.get('error')}")
                return 1
            _print(f"✓ shim 在 127.0.0.1:{result['port']}")
            _print(f"  provider base_url：http://127.0.0.1:{result['port']}/v1")
            return 0
        if args.action == "stop":
            shim.stop()
            _print("✓ 已停止")
            return 0
        if args.action == "stats":
            data = shim.stats(days=getattr(args, "days", 7))
            if getattr(args, "json", False):
                _print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            _print(f"近 {data['days']} 天：{data['requests']} 次请求，{data['failures']} 次失败")
            _print(f"11128（渠道校验）：{data['channel_reject']} 次")
            _print(f"排队码：{data['queue']} 次")
            _print(f"改词命中：{data['scrubbed_requests']} 次请求，共摘 {data['scrubbed_lines']} 行")
            if data["by_code"]:
                _print("按错误码：" + "，".join(f"{k}×{v}" for k, v in data["by_code"].items()))
            if data["by_model"]:
                _print("按模型：" + "，".join(f"{k}×{v}" for k, v in data["by_model"].items()))
            if data.get("dsml_recovered"):
                _print(f"DSML 救援：{data['dsml_recovered']} 次（模型把调用写成了文本）")
            body = data.get("body") or {}
            if body.get("samples"):
                _print(
                    f"请求体：均值 {body['avg_bytes'] // 1024} KB，"
                    f"p95 {body['p95_bytes'] // 1024} KB，最大 {body['max_bytes'] // 1024} KB，"
                    f"工具 schema 均值 {body['avg_tool_chars'] // 1024} KB"
                )
            speed = data.get("speed") or {}
            if speed.get("samples"):
                # p10 is the number that matters: the slow tail is what users feel.
                _print(
                    f"速度：中位 {speed['p50_bps'] / 1024:.1f} KB/s，"
                    f"最慢一成 {speed['p10_bps'] / 1024:.1f} KB/s，"
                    f"单请求中位 {speed['p50_ms'] / 1000:.1f} s"
                )
            growth = data.get("growth") or {}
            if growth.get("grew_requests"):
                _print(
                    f"体量突增：{growth['grew_requests']}/{growth['samples']} 次请求"
                    f"比上次大，最多 +{growth['max_growth'] // 1024} KB"
                )
            _print(f"结论：{data['verdict']}")
            return 0

        if args.action == "settings":
            patch = {}
            for item in args.set:
                key, _, value = item.partition("=")
                if value.lower() in ("true", "false"):
                    patch[key.strip()] = value.lower() == "true"
                else:
                    patch[key.strip()] = value
            current = shim.save_settings(patch) if patch else shim.settings()
            _print(json.dumps(current, ensure_ascii=False, indent=2))
            return 0
        state = shim.status()
        _print(f"{'运行中' if state['running'] else '未运行'}｜端口 {state['port'] or '—'}")
        _print(f"base_url：{state['base_url'] or '—'}")
        _print(f"token：{state['token_file']}")
        _print(json.dumps(state["settings"], ensure_ascii=False, indent=2))
        return 0

    if cmd == "image":

        result = upstream.image_generate(args.prompt, model=args.model,
                                         size=args.size or upstream.DEFAULT_IMAGE_SIZE)
        if not result.get("ok"):
            _print(f"✗ 生图失败：{result.get('error')}")
            return 1
        _print(f"✓ {result['model']} 扣 {result.get('credits')} 积分")
        for path in result["paths"]:
            _print(f"  {path}")
        return 0

    if cmd == "video":

        result = upstream.video_generate(args.prompt, model=args.model,
                                         seconds=args.seconds or upstream.DEFAULT_VIDEO_SECONDS,
                                         aspect_ratio=args.aspect_ratio or upstream.DEFAULT_VIDEO_ASPECT_RATIO,
                                         image_url=args.image_url)
        if not result.get("ok"):
            _print(f"✗ 生视频失败（{result.get('stage') or '?'}）：{result.get('error')}")
            return 1
        _print(f"✓ {result['model']} 扣 {result.get('credits')} 积分")
        _print(f"  {result['path']}")
        return 0

    if cmd == "doctor":
        import shutil
        state = _shim_state()
        checks = {
            # `uv` is only needed by the retired external-bridge install path. The shim
            # runs in-process, so reporting "uv missing" on a healthy install told the
            # user something was wrong when nothing was. Kept as an informational
            # field because a source checkout of `workbuddy2api` may still want it.
            "uv": shutil.which("uv") or "",
            "base_url": state.get("base_url"),
            "port": state.get("port"),
            "running": state.get("running"),
            "accounts_dir": str(local_store.accounts_dir()),
            "data_dir": str(local_store.data_dir()),
        }
        if getattr(args, "json", False):
            _print(json.dumps(checks, ensure_ascii=False, indent=2))
            return 0
        _print(f"本地服务：{'运行中' if checks['running'] else '未运行'}"
               f"（{checks['base_url'] or '—'}，端口 {checks['port'] or '—'}）")
        _print(f"账号目录：{checks['accounts_dir']}")
        _print(f"数据目录：{checks['data_dir']}")
        _print(f"uv：{checks['uv'] or '未安装（不影响使用，只有源码方式运行 workbuddy2api 才需要）'}")
        return 0

    _print(f"未知子命令：{cmd}")
    return 2
