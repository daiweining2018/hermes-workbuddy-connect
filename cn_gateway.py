"""CN 网关主机：允许名单 + 唯一一处校验（对应上游 `cn-gateway.ts`）。

## 为什么要有这个模块（上游 issue #220）

国内 chat 网关原本是硬编码常量 `https://copilot.tencent.com`。在按 TLS
ClientHello 的 SNI 做过滤的企业网络里，这个名字在握手完成前就被重置（ECONNRESET），
而**同一个网络里 WorkBuddy 桌面端却能用**——因为桌面端从自己的配置里读一份
failover 列表，还会用 `wb.tencentbuddy.com`。上游实测（2026-11-06）：
`copilot.tencent.com` 在 100ms 内 ECONNRESET，`wb.tencentbuddy.com` 正常返回
`401 Authorization Required`。

所以这个模块让用户能把插件指向**他的网络真正允许**的主机。

## 为什么是允许名单，而不是"随便填个 URL"

这个值会带上 `Authorization: Bearer <token>` 发给每一个国内请求，还包括 refresh
token 交换。可自由填写的基础地址因此是一个**凭据外泄原语**：任何能改设置的人
（同步过来的配置、共享的 dotfile、论坛上抄来的"修复方案"）都能把活凭据导到自己的
域名下。所以覆盖值只能从**闭集**里点名一个主机，不能是互联网上任意 URL。
集合是这几个品牌的可注册域，2026-11-06 实测对 chat / billing / catalog / busy
四类路由应答一致：

    copilot.tencent.com     出厂默认
    tencentbuddy.com        桌面端 failover.json 里列的那个
    workbuddy.cn            品牌主机
    codebuddy.cn            同门品牌主机，也是 billing 的 base

按**可注册域**放行，所以这些品牌的任意子域都合格，而仿冒域名
（`wb.tencentbuddy.com.evil.example`）不合格。

## 覆盖值不改变什么

`Origin` / `Referer` 仍然指向 billing 的 base：它们描述的是"请求来自哪个 web app"，
不是"这个 socket 连到哪"。按覆盖值改写它们会让身份声明自相矛盾，而没有任何好处。

## 拒绝要说出来

用户填了一个主机却拿到默认值，他就无法知道设置被忽略了，会继续去修一个已经修好的
网络。所以 `resolve()` 对非空但非法的值返回 `ok: False` + 具体原因，由调用方照实
说；只有**缺省或空白**才静默回落默认。
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CN_GATEWAY_DEFAULT = "https://copilot.tencent.com"

#: `doctor` 用的环境变量覆盖，对应设置里的同一字段。
#:
#: 为什么需要它：CLI 在自己的进程里跑，永远不加载插件设置；没有这个变量，
#: 用户通过卡片修好网络后跑 `doctor`，得到的报告仍然是按"会被重置的那个网关"
#: 测的。一个谎报自己探测了哪个主机的诊断工具，比没有这个工具更糟。
WORKBUDDY_CN_BASE_ENV = "WORKBUDDY_CN_BASE"

#: 覆盖值可以点名的主机，按可注册域计。
#:
#: 闭集就是本模块头里说的那条安全边界。往这里加主机是一次刻意行为，必须附一次
#: 实测证明它应答国内路由，而不是"猜这个品牌应该也行"。
ALLOWED_CN_DOMAINS = (
    "copilot.tencent.com",
    "tencentbuddy.com",
    "workbuddy.cn",
    "codebuddy.cn",
)

def state_path() -> Path:
    """设置文件位置，跟着既有状态目录走，而不是自己拼 `$HOME`。"""
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "cn-gateway.json"


def is_known_cn_host(hostname: str) -> bool:
    """`hostname` 是否属于上面那几个品牌。

    按可注册域匹配（`host == domain` 或 `host.endswith('.' + domain)`），
    所以 `wb.tencentbuddy.com` 和 `copilot.internal.tencentbuddy.com` 都合格，
    而 `tencentbuddy.com.evil.example` 不合格。
    """
    lowered = (hostname or "").strip().lower()
    if not lowered:
        return False
    return any(lowered == domain or lowered.endswith("." + domain) for domain in ALLOWED_CN_DOMAINS)


def resolve(value: str | None) -> dict[str, Any]:
    """把用户填的值解析成国内网关 base。

    - 缺省/空白 → 默认，`overridden: False`
    - 非法 → `ok: False` + `reason`，调用方必须照实说，不能静默回落
    """
    raw = (value or "").strip() if isinstance(value, str) else ""
    if raw == "":
        return {"ok": True, "base": CN_GATEWAY_DEFAULT, "host": "copilot.tencent.com", "overridden": False}

    if "://" not in raw:
        raw_url = "https://" + raw
    else:
        raw_url = raw

    parsed = urllib.parse.urlsplit(raw_url)
    if not parsed.scheme or not parsed.hostname:
        return {"ok": False, "reason": "malformed", "value": value or ""}
    if parsed.scheme.lower() != "https":
        return {"ok": False, "reason": "insecure", "value": value or ""}
    if not is_known_cn_host(parsed.hostname):
        return {"ok": False, "reason": "unknown-host", "value": value or ""}

    base = f"https://{parsed.hostname.lower()}"
    return {"ok": True, "base": base, "host": parsed.hostname.lower(), "overridden": True}


def load_override() -> str | None:
    """读设置文件里的覆盖值；损坏的文件按"没设过"处理。"""
    path = state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("base") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def save_override(value: str | None) -> dict[str, Any]:
    """写入覆盖值。空白表示清除（回到默认）。"""
    path = state_path()
    if not (value or "").strip():
        try:
            path.unlink()
        except OSError:
            pass
        return {"ok": True, "cleared": True, "base": CN_GATEWAY_DEFAULT}

    checked = resolve(value)
    if not checked.get("ok"):
        return checked
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import state_files
        state_files.write_json(path, {"base": checked["base"]}, indent=2)
    except OSError as exc:
        return {"ok": False, "reason": "unwritable", "error": str(exc), "value": value or ""}
    return {"ok": True, "base": checked["base"], "path": str(path)}


def configured() -> dict[str, Any]:
    """当前生效的解析结果：环境变量 > 设置文件 > 默认。"""
    env_value = os.environ.get(WORKBUDDY_CN_BASE_ENV)
    if env_value:
        return resolve(env_value)
    return resolve(load_override())


def base() -> str:
    """生效的国内网关 base；被拒绝时回落默认，调用方可用 `configured()` 拿原因。"""
    result = configured()
    return result["base"] if result.get("ok") else CN_GATEWAY_DEFAULT


#: 实测应答国内路由的四个主机（2026-11-06，见模块头）。顺序即备选顺序。
KNOWN_HOSTS = (
    "https://copilot.tencent.com",
    "https://wb.tencentbuddy.com",
    "https://www.workbuddy.cn",
    "https://www.codebuddy.cn",
)


def candidates() -> list[str]:
    """连接失败时按顺序尝试的主机：先用户指定的，再其余允许的。

    顺序是刻意的：用户点名的主机优先（他可能就是为了绕开被重置的那个），
    默认主机排第二（它最可能被过滤），桌面端的 failover 主机排在其后。
    """
    current = base()
    order = [current]
    for host in KNOWN_HOSTS:
        if host not in order:
            order.append(host)
    return order


def probe(host: str | None = None, *, timeout: float = 6.0) -> dict[str, Any]:
    """只读探测某个主机是否应答（不看状态码，只看是否被重置）。

    任何 HTTP 状态码都算"通"：上游实测被允许的主机回 `401 Authorization Required`，
    那正是我们想要的证据——连接建立了。只有连接层的失败才算不通。
    """
    target = (host or base()).rstrip("/")
    url = target + "/v1/models"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return {"host": target, "ok": True, "status": response.status, "detail": "answered"}
    except urllib.error.HTTPError as exc:
        return {"host": target, "ok": True, "status": exc.code, "detail": "answered"}
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {"host": target, "ok": False, "status": None, "detail": str(reason)[:120]}


def describe() -> str:
    """一行状态，给 CLI / 卡片用。"""
    result = configured()
    if not result.get("ok"):
        reason = {
            "malformed": "不是合法的 URL",
            "insecure": "不是 https",
            "unknown-host": "不在允许名单里",
        }.get(result.get("reason", ""), "无法识别")
        return f"网关设置被拒绝（{reason}：{result.get('value')}），当前仍用默认 {CN_GATEWAY_DEFAULT}"
    if result.get("overridden"):
        return f"网关：{result['base']}（用户指定）"
    return f"网关：{result['base']}（默认）"
