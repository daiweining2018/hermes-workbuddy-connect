"""Device identity, in the two tiers DSH settled on — and the same hard rules.

Upstream binds every request to `account(uid) + device`, through three headers:

    X-Machine-ID    derived, 36 hex
    X-Session-ID    derived, 36 hex, different purpose → different value
    X-Device-Token  the real SDK token, opaque `v3:` blob, ~10 min TTL

Tier 1 (virtual) is derived from `uid + this machine's salt`. It is not a real
device and contains nothing from one; it exists so that one account on this
machine looks like one stable device, and a different account looks like a
different one.

Tier 2 (real) reads the token the official client refreshes. It is strictly
better *as a claim*, and strictly worse *as an asset*: minutes of validity, and
it is a device identity that must not leak.

The two tiers are MUTUALLY EXCLUSIVE. Sending a derived id next to a real token
proves inconsistency — the token says "official client", the derived value says
"someone else's guess". Tier 2 wins when it is available.

Rules that are not negotiable, each one learned from a way this breaks:

* A salt that cannot be read is NEVER replaced. Replacing it changes the device,
  and device hopping is the exact signal the risk system looks for. `unreadable`
  stops header injection instead of healing itself.
* A salt that cannot be written is not degraded to an in-memory value: a salt
  that changes every process start is worse than no salt at all.
* The token file is capped at 4 KB, not 1 KB — the real token measures ~1210
  characters and a 1 KB cap silently reads it as "absent".
* Failures never print the token. Path, state, age only.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any


SALT_VERSION = 1
SALT_FILE_NAME = ".workbuddy-device.json"
SALT_LENGTH = 64           # 32 random bytes, lowercase hex
DEVICE_ID_LENGTH = 36      # 18 bytes of sha256, shaped like a UUID without dashes
DEVICE_ID_NAMESPACE = "hermes-workbuddy-connect/device/v1"

TOKEN_MAX_BYTES = 4096
TOKEN_DEFAULT_TTL_MS = 5 * 60 * 1000
TOKEN_FILE_ENV = "WORKBUDDY_DEVICE_TOKEN_FILE"


import local_store
import state_files

def state_dir() -> Path:
    return Path(local_store.accounts_dir()).parent


def salt_path() -> Path:
    return state_dir() / SALT_FILE_NAME


def is_salt(value: str) -> bool:
    return len(value) == SALT_LENGTH and all(c in "0123456789abcdef" for c in value)


def is_device_id(value: str) -> bool:
    return len(value) == DEVICE_ID_LENGTH and all(c in "0123456789abcdef" for c in value)


# ------------------------------------------------------------------ tier one


def read_salt() -> dict[str, Any]:
    """`ok` / `absent` / `unreadable` / `unwritable` — never "heal" a bad file."""
    path = salt_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"state": "absent", "path": str(path)}
    except OSError as exc:
        return {"state": "unreadable", "path": str(path), "reason": f"读不出来：{exc}"}
    try:
        document = json.loads(raw)
    except ValueError:
        return {"state": "unreadable", "path": str(path), "reason": "不是合法 JSON"}
    if not isinstance(document, dict):
        return {"state": "unreadable", "path": str(path), "reason": "顶层不是对象"}
    if document.get("version") != SALT_VERSION:
        return {"state": "unreadable", "path": str(path),
                "reason": f"版本是 {document.get('version')!r}，本版本只认 {SALT_VERSION}"}
    salt = document.get("salt")
    if not isinstance(salt, str) or not is_salt(salt):
        return {"state": "unreadable", "path": str(path), "reason": "盐不是 64 位小写十六进制"}
    return {"state": "ok", "path": str(path), "salt": salt}


def ensure_salt() -> dict[str, Any]:
    """Create the salt only when the file is genuinely absent."""
    current = read_salt()
    if current["state"] != "absent":
        return current
    salt = os.urandom(32).hex()
    try:
        path = salt_path()
        # `state_files.write_json` rather than `<name>.tmp`: two processes (the card
        # and the CLI, or two request threads) racing on the same fixed temp name can
        # publish each other's bytes, and a half-written salt reads as "unreadable",
        # which permanently disables device headers on this machine.
        state_files.write_json(path, {"version": SALT_VERSION, "salt": salt}, indent=None)
    except OSError as exc:
        return {"state": "unwritable", "path": str(salt_path()), "reason": f"写不进去：{exc}"}
    return {"state": "ok", "path": str(salt_path()), "salt": salt}


def derive_device_id(uid: str, purpose: str, salt: str) -> str:
    """`sha256(namespace \\0 salt \\0 purpose \\0 uid)` → 36 hex, or "" when unusable.

    The namespace carries a version on purpose: changing the input format without
    bumping it would silently re-identify every account as a new device.
    """
    if not uid or not salt or purpose not in ("machine", "session"):
        return ""
    digest = hashlib.sha256(
        f"{DEVICE_ID_NAMESPACE}\0{salt}\0{purpose}\0{uid}".encode("utf-8")
    ).hexdigest()
    return digest[:DEVICE_ID_LENGTH]


# ------------------------------------------------------------------ tier two


_token_cache: dict[str, Any] = {"at": 0.0, "path": "", "readout": None}


def _node_platform() -> str:
    """`sys.platform` 的 Node/Electron 拼法。

    两边只在 Windows 上分叉：Python 说 `win32`（这是历史遗留的名字，跟 32 位无关），
    Node 也说 `win32`；但 macOS 上 Python 说 `darwin`、Node 也说 `darwin`，Linux
    同为 `linux`。真正需要映射的是 `cygwin` 这类更冷门的取值——碰到没见过的平台就
    原样返回，报错不如报真话。
    """
    return {"win32": "win32", "cygwin": "win32"}.get(sys.platform, sys.platform)


def _node_arch() -> str:
    """`platform.machine()` 的 Node/Electron 拼法。

    `AMD64` / `x86_64` / `x64` 是同一个东西的三个名字，而三元组（`win32-x64`）
    只用 `x64`。不映射的话，同样的机器在 SDK 页显示 `win32-AMD64`，跟上游截图
    并排看会像是两种不同的构建。
    """
    machine = (platform.machine() or "").lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86", "i386", "i686"):
        return "ia32"
    return machine or "unknown"


def enabled() -> bool:
    """Whether device headers may be sent at all.

    The switch behind `device.enabled` gates discovery, the child process and
    prewarming, so every reader has to ask the same question the same way. Only an
    explicit `False` turns it off: a missing key means the default (on), and treating
    "absent" as "off" would silently stop sending headers on a fresh install.
    """
    try:
        configured = read_settings().get("device") or {}
    except Exception:  # noqa: BLE001 - an unreadable settings file keeps the default
        return True
    return configured.get("enabled") is not False


def fallback_allowed() -> bool:
    """Whether an unavailable SDK may fall back to the salt-derived virtual pair.

    Only the `auto` tier consults this: `real` never falls back and `virtual` never
    reads a token, so the three paths do not overlap.
    """
    try:
        configured = read_settings().get("device") or {}
    except Exception:  # noqa: BLE001 - same reason as `enabled`
        return True
    return configured.get("fallback_to_virtual") is not False


def token_file() -> str:
    """Explicit setting first, env var second — one value, two readers."""
    try:
        configured = (read_settings().get("device") or {}).get("token_file") or ""
    except Exception:  # noqa: BLE001 - an unreadable settings file means "not configured", not a crash
        configured = ""
    if configured:
        return str(configured)
    return (os.environ.get(TOKEN_FILE_ENV) or "").strip()


def read_settings() -> dict[str, Any]:
    import shim

    return shim.settings()


def read_device_token(*, force: bool = False) -> dict[str, Any]:
    """The external `X-Device-Token`, re-read at most once per TTL.

    Sources, in order — and the order is the whole design:

    1. **An explicit token file.** If the user configured one, they asked for it,
       and it wins over anything discovered. This also keeps the old setup
       working (a script that refills the file, a hand-pasted token).
    2. **The desktop app's SDK.** This is the tier that makes the plugin
       self-sufficient: `turing_sdk` asks the installed app for a token, so a
       user who has WorkBuddy Desktop needs no file and no script. Without this
       step the "real" tier was scaffolding with nothing to produce a token.
    3. **Nothing.** `absent` with a reason that says which of the two it was —
       "no desktop app found" and "the SDK is there but would not answer" call
       for different fixes, so they must not collapse into one message.

    The file branch accepts both a bare value and `{"token": ..., "ts": ...}`:
    the official cache writes the envelope, and pointing this at a bare-value
    file must not inject the whole JSON as if it were a token.
    """
    path = token_file()
    if path:
        return _read_token_file(path, force=force)

    # No file configured: the SDK is the source. It caches its own answer for
    # `TOKEN_TTL_MS`, so this is not a subprocess per request.
    try:
        import turing_sdk  # noqa: PLC0415 - lazy: keeps import-time cheap and avoids a cycle

        sdk_readout = turing_sdk.read_token(force=force)
    except Exception as exc:  # noqa: BLE001 - the SDK tier must never break a request
        return {"state": "absent", "reason": f"SDK 不可用：{type(exc).__name__}"}

    state = sdk_readout.get("state")
    if state == "ok":
        return {
            "state": "ok",
            "token": sdk_readout.get("token", ""),
            "path": sdk_readout.get("path", ""),
            "source": "sdk",
            "ageMs": int(sdk_readout.get("ageMs") or 0),
        }
    if state == "disabled":
        return {"state": "absent", "reason": "设备开关已关闭"}
    # `missing` and `error` stay distinguishable all the way to the panel.
    reason = sdk_readout.get("reason") or "取不到设备 token"
    return {"state": "absent", "reason": reason, "source": "sdk"}


def _read_token_file(path: str, *, force: bool = False) -> dict[str, Any]:
    """Read a token from a file the user pointed us at.

    Split out of `read_device_token` only so the source chain stays readable:
    this branch has four failure states (missing, unreadable, too large, empty)
    and inlining them buried the decision about where a token comes from.
    """
    now = time.time()
    cached = _token_cache.get("readout")
    if (not force and cached and _token_cache.get("path") == path
            and (now - _token_cache.get("at", 0)) * 1000 < TOKEN_DEFAULT_TTL_MS):
        return cached
    target = Path(os.path.expandvars(os.path.expanduser(path)))
    try:
        info = target.stat()
    except OSError as exc:
        readout = {"state": "unreadable", "path": str(target), "reason": f"读不到：{exc}"}
        _token_cache.update({"at": now, "path": path, "readout": readout})
        return readout
    if info.st_size > TOKEN_MAX_BYTES:
        readout = {"state": "too-large", "path": str(target),
                   "reason": f"{info.st_size} 字节，上限 {TOKEN_MAX_BYTES}"}
        _token_cache.update({"at": now, "path": path, "readout": readout})
        return readout
    try:
        raw = target.read_text(encoding="utf-8").strip()
    except OSError as exc:
        readout = {"state": "unreadable", "path": str(target), "reason": f"读不出来：{exc}"}
        _token_cache.update({"at": now, "path": path, "readout": readout})
        return readout
    token = raw
    if raw.startswith("{"):
        try:
            envelope = json.loads(raw)
        except ValueError:
            envelope = None
        if isinstance(envelope, dict):
            candidate = envelope.get("token") or envelope.get("deviceToken") or ""
            token = candidate if isinstance(candidate, str) else ""
    if not token:
        readout = {"state": "unreadable", "path": str(target), "reason": "文件里没有 token"}
        _token_cache.update({"at": now, "path": path, "readout": readout})
        return readout
    readout = {"state": "ok", "path": str(target), "token": token, "source": "file",
               "ageMs": int((now - info.st_mtime) * 1000)}
    _token_cache.update({"at": now, "path": path, "readout": readout})
    return readout


# --------------------------------------------------------------- composition


# ── per-account device profile ────────────────────────────────────────────────
#
# Upstream's `device-profile` route lets a user choose the tier per account and
# override the derived ids. That matters when several accounts share one machine:
# derived ids are a function of (uid, salt), so two accounts already differ — but a
# user who wants a specific machineId (a test rig, a reproducible report) has no way
# to say so until we can store it.
#
# Ported with upstream's two decisions intact:
#
# * **No draft.** Changing this takes effect immediately. A device identity that
#   needs a save button makes "what did I actually send?" a guess, and the whole
#   point of the control is knowing that.
# * **A mode change and an account override are separate `kind`s**, because they
#   answer different questions: which tier this machine uses, versus what one
#   account claims.

PROFILE_FORMAT = 1


def profile_path() -> Path:
    return state_dir() / "device-profile.json"


def read_profile() -> dict[str, Any]:
    """The stored profile: `{mode, accounts: {id: {machineId, sessionId}}}`."""
    try:
        raw = json.loads(profile_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mode": "", "accounts": {}}
    if not isinstance(raw, dict):
        return {"mode": "", "accounts": {}}
    mode = str(raw.get("mode") or "").strip().lower()
    accounts = raw.get("accounts")
    clean: dict[str, dict[str, str]] = {}
    if isinstance(accounts, dict):
        for account_id, entry in accounts.items():
            if not isinstance(entry, dict):
                continue
            row = {}
            for key in ("machineId", "sessionId"):
                value = str(entry.get(key) or "").strip()
                # A stored id that is not a device id is dropped rather than sent:
                # the upstream rejects a malformed one, and a stale value would
                # fail every request instead of falling back to the derived pair.
                if value and is_device_id(value):
                    row[key] = value
            if row:
                clean[str(account_id)] = row
    return {"mode": mode if mode in ("virtual", "real") else "", "accounts": clean}


def _write_profile(profile: dict[str, Any]) -> None:
    target = profile_path()
    payload = {"version": PROFILE_FORMAT,
               "mode": profile.get("mode") or "",
               "accounts": profile.get("accounts") or {}}
    # Same reasoning as `ensure_salt`: the card and the CLI both write this file, and
    # a shared `device-profile.json.tmp` lets one writer publish the other's bytes.
    # Losing this file silently flips every account back to the derived device id.
    state_files.write_json(target, payload, indent=1)


def set_mode(mode: str) -> dict[str, Any]:
    """Choose the tier this machine uses; empty hands the choice back to config."""
    text = str(mode or "").strip().lower()
    if text and text not in ("virtual", "real"):
        raise ValueError("mode must be virtual or real")
    profile = read_profile()
    profile["mode"] = text
    _write_profile(profile)
    return {"ok": True, **read_profile()}


def randomize_account(account_id: str) -> dict[str, Any]:
    """Mint fresh machine and session ids for one account.

    A user-facing "randomize" control, for the case the derived ids stop being accepted: a device
    fingerprint the platform has decided it does not like cannot be argued with, and the derived
    value is deterministic by design, so nothing short of a new one changes the answer.

    Minted with `secrets.token_hex`, not `random`: this value goes on the wire as an identity, and
    a predictable one would let another process reproduce it. 36 characters, matching
    `is_device_id` — the same length the platform's own ids use.
    """
    account_key = str(account_id or "").strip()
    if not account_key:
        raise ValueError("accountId is required")
    profile = read_profile()
    row = dict(profile["accounts"].get(account_key) or {})
    # Both ids are replaced together: randomizing one and inheriting the other leaves half the old
    # fingerprint on the wire, which is the state this control exists to get out of.
    row["machineId"] = secrets.token_hex(18)
    row["sessionId"] = secrets.token_hex(18)
    profile["accounts"][account_key] = row
    _write_profile(profile)
    return {"ok": True, **read_profile()}


def set_account(account_id: str, *, machine_id: str | None = None,
                session_id: str | None = None) -> dict[str, Any]:
    """Override one account's derived ids; an empty string clears that override."""
    account_key = str(account_id or "").strip()
    if not account_key:
        raise ValueError("accountId is required")
    profile = read_profile()
    row = dict(profile["accounts"].get(account_key) or {})
    for key, value in (("machineId", machine_id), ("sessionId", session_id)):
        if value is None:
            continue
        text = str(value).strip()
        if text and not is_device_id(text):
            raise ValueError(f"{key} must be 36 lowercase hex characters")
        if text:
            row[key] = text
        else:
            row.pop(key, None)
    if row:
        profile["accounts"][account_key] = row
    else:
        profile["accounts"].pop(account_key, None)
    _write_profile(profile)
    return {"ok": True, **read_profile()}


def profile_document() -> dict[str, Any]:
    """GET payload: the stored profile plus what each tier would send right now."""
    profile = read_profile()
    return {
        "ok": True,
        "mode": profile["mode"] or "auto",
        "modeSource": "stored" if profile["mode"] else "config",
        "accounts": profile["accounts"],
        "availableTiers": ["virtual", "real"],
    }


def identity_for(credential: dict[str, Any] | None, *,
                 config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Which device headers this request carries, and why.

    Returns `{"tier": "token"|"virtual"|"none", "headers": {...}, "detail": {...}}`.
    `detail` is safe to print: no token bytes, ever.
    """
    config = config or {}
    device = config.get("device") or {}
    if device.get("enabled") is False:
        return {"tier": "none", "headers": {}, "detail": {"reason": "device.enabled = false"}}
    # 关掉「取不到真实设备时退回虚拟值」= 用户要求宁可没有设备头，也不冒充派生身份。
    # 这个开关只影响 `auto`：显式选了 `real` 的账号本来就不退回（见下面那条分支），
    # 显式选了 `virtual` 的账号根本不去取 token。三条路互不重叠。
    if device.get("fallback_to_virtual") is False:
        fallback_allowed = False
    else:
        fallback_allowed = True

    uid = str((credential or {}).get("uid") or "")
    account_id = str((credential or {}).get("id") or "")

    # A stored mode outranks config: the user said "this machine is X" through the
    # card, and config.yaml is the default that choice overrides.
    profile = read_profile()
    mode = profile["mode"]
    if mode == "virtual":
        # Force the derived tier even when a real token file exists.
        token_readout = {"state": "skipped"}
    else:
        token_readout = read_device_token()
    if token_readout.get("state") == "ok":
        return {
            "tier": "token",
            "headers": {"X-Device-Token": token_readout["token"]},
            "detail": {"path": token_readout.get("path"),
                       "ageMs": token_readout.get("ageMs"),
                       "note": "真实档：不再叠加派生 id，两者同时出现等于自证不一致"},
        }
    if mode == "real":
        return {"tier": "none", "headers": {},
                "detail": {"reason": "选择了真实档但没有可用的设备 token",
                           "note": "真实档缺少 token 时宁可不发设备头，也不退回派生 id"}}
    if not fallback_allowed:
        return {"tier": "none", "headers": {},
                "detail": {"reason": "取不到真实设备，且已关闭退回虚拟值",
                           "note": "没有 token 且不允许退回时，宁可不发设备头"}}

    salt_readout = ensure_salt()
    if salt_readout.get("state") != "ok":
        return {"tier": "none", "headers": {},
                "detail": {"salt": salt_readout.get("state"),
                           "reason": salt_readout.get("reason", "盐不可用"),
                           "note": "盐不可用时宁可不发设备头，也不换一个新盐"}}
    salt = salt_readout["salt"]
    machine = derive_device_id(uid, "machine", salt)
    session = derive_device_id(uid, "session", salt)
    if not machine:
        return {"tier": "none", "headers": {}, "detail": {"reason": "没有 uid，无法派生"}}

    # A per-account override wins over the derived pair: that is the one thing the
    # user explicitly asked to control, and the derived value is only a default.
    override = profile["accounts"].get(account_id) or {}
    machine = override.get("machineId") or machine
    session = override.get("sessionId") or session
    return {
        "tier": "virtual",
        "headers": {"X-Machine-ID": machine, "X-Session-ID": session},
        "detail": {"salt": "ok", "path": salt_readout.get("path"),
                   "token": token_readout.get("state"),
                   "override": bool(override.get("machineId") or override.get("sessionId"))},
    }


def status() -> dict[str, Any]:
    """For `doctor`: the tier in use and every state that led to it."""
    import upstream

    credential = upstream.active_credential()
    identity = identity_for(credential)
    token = read_device_token()
    result = {
        "ok": True,
        "tier": identity["tier"],
        "on_wire": sorted(identity["headers"]),
        "salt": {k: v for k, v in read_salt().items() if k != "salt"},
        "token": {k: v for k, v in token.items() if k != "token"},
        "detail": identity["detail"],
    }
    # 状态机的"下一步"与令牌剩余寿命（上游 device-state.ts 的输出项）
    try:
        rich = state(credential)
        result["action"] = rich["action"]
        result["token"]["expires_in_s"] = rich["token"].get("expires_in_s")
    except Exception:  # noqa: BLE001 - 状态读数失败不该让 status 挂掉
        pass
    return result


# ------------------------------------------------------------------- state


def sdk_report() -> dict[str, Any]:
    """上游 `GET /device-sdk` 的形状：这一页要回答"能不能取到真实设备参数"。

    与 `status()` 的区别是**只回答 SDK 这件事**：`status()` 描述"这次请求带了什么头"，
    而 SDK 页问的是"本机装没装桌面端、那枚 token 是哪来的、还能撑多久"。两者共用
    `read_device_token()`，所以页面上的 token 就是真正会被发出去的那一枚——另开一条
    读取路径迟早会与实发值不一致。

    形状对齐 `dsh-connect-workbuddy` 的 `WorkBuddyDeviceSdkReport`：

    * `sdk.state` — `disabled` / `ready` / `missing` / `error`
    * `sdk.bundle` / `runtime` — 承载 SDK 的可执行体与运行时
    * `token.state` — `ok` / `stale` / `absent` / `unreadable`
    * `tier` — 本次请求实际走的档位

    **不返回 token 字节**：`masked` 是前 6 位加省略号，完整值只能由
    `read_device_token()` 的持有者（`/device/token?reveal`）给出。

    `sdk.bundle` 的诚实边界：上游读的是**已安装桌面端的 SDK**，本插件现在也从同一个
    地方读——`turing_sdk.discover_dir()` 在桌面端安装目录里找 `turing-sdk`，再交给
    Node 子进程调原生模块。所以两边的 `bundle` 是同一个事实（宿主三元组），不再是
    "一个是 SDK、一个是 token 文件"的两种东西。

    `sdk.path` 报的是**这份回答的落点**：配置了 token 文件就是那个文件，否则是发现到的
    SDK 目录。它曾经只在配置了文件时才有值，于是"自动发现到 SDK"这一档会显示成空路径，
    读起来像什么都没找到——把已知的落点报成未知，和编一个假值一样是错的。
    """
    # 走公开读取器，而不是在这里再解释一遍"什么算关闭"——`enabled()` 与
    # `identity()` 用的是同一份语义，两处各写一遍迟早会分叉。
    switched_on = enabled()
    token = read_device_token()

    # 上游把 disabled 排在最前，且不落进 error：关掉开关的人不是遇到故障，
    # 给他一条红色错误会让他以为要修什么。
    #
    # `bundle` 是**宿主三元组**（`win32-x64`），不是插件版本号。
    # 上游的 `bundle` 只在"这就是这一行要报的东西"时才有意义：它拼的是
    # `platform-arch`（见 DSH `bundledSdkBundleId()`），回答"这份 SDK 是给哪个
    # 宿主编译的"。我们原先填的是 `plugin_version.VERSION`，于是这一行显示成
    # `0.33.0`——那是插件的版本，答不上 SDK 的宿主，读起来还像是 SDK 的版本号。
    # 版本号属于卡片头部，不属于这一行；这里报真实的三元组。
    #
    # `arch` 也不能直接用 `platform.machine()`：它给出 `AMD64`，而三元组里
    # Node/Electron 用的是 `x64`。两个词指同一件事，摆在一起就会像是两台机器。
    bundle = f"{_node_platform()}-{_node_arch()}"

    # 来源链：配置的文件优先，否则是自动发现到的 SDK 目录。`read_device_token()`
    # 已经按这个顺序取过 token，这里问同一个模块要路径，避免两处各算一遍。
    configured = token_file()
    sdk_info: dict[str, Any] = {}
    try:
        import turing_sdk  # noqa: PLC0415 - 懒加载，避免循环导入

        sdk_info = turing_sdk.probe() if switched_on else {}
    except Exception:  # noqa: BLE001 - 诊断失败不该让整页 500
        sdk_info = {}

    bundle_path = ""
    if configured:
        bundle_path = os.path.expandvars(os.path.expanduser(configured))
    elif sdk_info.get("dir"):
        bundle_path = str(sdk_info["dir"])

    # `runtime` 是承载这枚 token 的宿主。上游报 `electron x.y.z`，我们报自己真实的
    # 运行时，而不是抄一个 electron 版本号（那会是纯编造）。
    runtime = f"python {sys.version.split()[0]}"

    if not switched_on:
        sdk_state = "disabled"
    elif sdk_info.get("state") in ("ready", "missing", "error"):
        # SDK 探针已经把三种情形分开了：找得到且能加载、找不到、找到但坏了。
        # 这三种要分开报，因为它们对应三种不同的处理方式。
        sdk_state = str(sdk_info["state"])
    elif token.get("state") in ("ok", "stale"):
        # 探针没给结论（例如 SDK 模块自己抛了），但用户配置的文件里有一枚能用的
        # token——真实档实际可用，所以这一页不能报 missing。
        sdk_state = "ready"
    else:
        sdk_state = "missing"

    identity = identity_for(upstream_active_credential())
    tier = identity.get("tier")
    tier_name = {"token": "real", "virtual": "virtual"}.get(tier, "virtual")

    # 「线上身份」：这一次请求实际会带的头名，以及派生盐的状态。上游 SDK 页没有
    # 这两行（它的实现里只有一个 token），但本插件有两个档位，光说"虚拟档"不能
    # 告诉用户上游究竟看到了什么。头名不含值，可以安全显示。
    on_wire = sorted((identity.get("headers") or {}).keys())
    salt_state = {}
    try:
        salt = ensure_salt()
        salt_state = {"state": salt.get("state"), "path": salt.get("path")}
    except Exception:  # noqa: BLE001 - 盐读不到不该让整页不可用
        salt_state = {"state": "unavailable"}

    payload: dict[str, Any] = {
        "ok": True,
        "sdkEnabled": switched_on,
        # 这两个值是这一页两个复选框的初值。放在快照里而不是让卡片另读一次设置：
        # 一屏里"开关显示关闭"但"状态行显示正常"是这类页面最常见的假象。
        "sdkFallbackToVirtual": fallback_allowed(),
        "sdkDir": configured,
        "tier": tier_name,
        "onWire": on_wire,
        "salt": salt_state,
        "sdk": {
            "state": sdk_state,
            "bundle": bundle,
            "path": bundle_path,
            "platform": _node_platform(),
            "arch": _node_arch(),
            "runtime": runtime,
        },
        "token": {},
    }
    # token 来自哪里，是这一页第二个要回答的问题：文件是用户自己喂的，SDK 是
    # 桌面端给的。两者都叫"真实档"，但坏掉时修法完全不同。
    if token.get("source"):
        payload["sdk"]["source"] = str(token["source"])
    if sdk_info.get("node"):
        payload["sdk"]["node"] = str(sdk_info["node"])
    if token.get("reason") or sdk_info.get("reason"):
        payload["sdk"]["reason"] = str(token.get("reason") or sdk_info.get("reason"))
    if token.get("state") in ("ok", "stale"):
        raw = str(token.get("token") or "")
        payload["token"] = {
            "state": token["state"],
            # masked 只给前 6 位：这一页会被截图、会被贴进 issue。
            "masked": (raw[:6] + "…") if raw else "",
            "length": len(raw),
            "fetchedAtMs": token.get("fetchedAtMs"),
        }
        if token.get("reason"):
            payload["token"]["reason"] = str(token["reason"])
    else:
        payload["token"] = {"state": token.get("state") or "absent", "masked": "", "length": 0}
        if token.get("reason"):
            payload["token"]["reason"] = str(token["reason"])
    return payload


def upstream_active_credential() -> dict[str, Any] | None:
    """当前生效的凭据，读失败时给 None 而不是抛：SDK 页的其余部分仍然有意义。"""
    try:
        import upstream  # noqa: PLC0415

        return upstream.active_credential()
    except Exception:  # noqa: BLE001
        return None


def format_wait(seconds: Any) -> str:
    """A wait duration in the unit a person would use.

    Minutes only is the wrong unit twice over: a 30-hour cooldown reads as "1800 分钟", which no one
    converts in their head, and a 20-second wait reads as "0 分钟", which reads as "expired".

    Tiers, each chosen because the next unit up would lose information the reader wants:

    * under a minute — seconds, because rounding to 0 is a lie;
    * under an hour — minutes;
    * under two days — hours, because a cooldown is planned in hours;
    * beyond that — days.

    A negative or unreadable value answers "" rather than a number: an elapsed cooldown should
    render as nothing, not as "0 分钟".
    """
    try:
        total = float(seconds)
    except (TypeError, ValueError):
        return ""
    if total != total or total < 0:  # NaN or negative
        return ""
    if total < 60:
        return f"{int(total)} 秒"
    minutes = int(total // 60)
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = total / 3600.0
    if total < 2 * 24 * 3600:
        # One decimal below ten hours, whole hours above: "1.5 小时" is useful, "17.3 小时" is
        # noise, and rounding 17.6 to 18 is the precision the reader actually plans with.
        return f"{hours:.1f} 小时".replace(".0 小时", " 小时") if hours < 10 else f"{round(hours)} 小时"
    return f"{round(total / 86400)} 天"


def state(credential: dict[str, Any] | None = None, *,
          config: dict[str, Any] | None = None) -> dict[str, Any]:
    """设备身份的可打印状态：三档、盐/令牌的新鲜度、以及下一步该做什么。

    对应上游 `device-state.ts` / `device-token.ts` 的状态机输出。**只输出状态，
    绝不输出令牌内容**——路径、状态、年龄、到期时间可以打，字节不行。
    """
    import time as _time

    settings = read_settings()
    device_config = (config or {}).get("device") or {}
    enabled = device_config.get("enabled", settings.get("device", {}).get("enabled", True)) is not False

    salt_readout = read_salt()
    token_readout = read_device_token()
    identity = identity_for(credential, config=config or settings)

    token_state = str(token_readout.get("state") or "")
    token_age = token_readout.get("ageMs")
    ttl = token_readout.get("ttlMs")
    expires_in = None
    if isinstance(token_age, (int, float)) and isinstance(ttl, (int, float)) and ttl > 0:
        expires_in = max(0, int((ttl - token_age) / 1000))

    if not enabled:
        action = "device.enabled = false：不发任何设备头（这是显式选择，不是故障）"
    elif token_state == "ok":
        action = "真实档在用：不要同时发派生 id，两者并存等于自证不一致"
    elif salt_readout.get("state") != "ok":
        action = "盐不可用：宁可不发设备头，也不换一个新盐（换盐=换设备，是风控最敏感的信号）"
    elif identity.get("tier") == "virtual":
        action = "派生档在用：缺真实令牌时这是正常状态"
    else:
        action = "没有 uid，无法派生：先登录一个账号"

    return {
        "ok": True,
        "enabled": enabled,
        "tier": identity.get("tier"),
        "headers": sorted(identity.get("headers") or {}),
        "salt": {"state": salt_readout.get("state"), "path": salt_readout.get("path")},
        "token": {
            "state": token_state,
            "path": token_readout.get("path"),
            "age_s": int(token_age / 1000) if isinstance(token_age, (int, float)) else None,
            "expires_in_s": expires_in,
        },
        "action": action,
        "checked_at": int(_time.time()),
    }


def describe_state(readout: dict[str, Any]) -> str:
    """一行话，给 CLI 用。"""
    token = readout.get("token") or {}
    salt = readout.get("salt") or {}
    tier = {"token": "真实令牌", "virtual": "派生", "none": "不发"}.get(str(readout.get("tier")), "?")
    bits = [f"档位 {tier}"]
    bits.append(f"盐 {salt.get('state') or '?'}")
    if token.get("state") == "ok":
        exp = token.get("expires_in_s")
        bits.append(f"令牌有效（约 {format_wait(exp)}后到期）" if isinstance(exp, int) else "令牌有效")
    else:
        bits.append(f"令牌 {token.get('state') or '无'}")
    return "｜".join(bits) + f" → {readout.get('action')}"


# ------------------------------------------------------------------- state


