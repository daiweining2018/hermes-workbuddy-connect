"""The Turing Shield SDK port: ask the desktop app's own SDK for a device token.

Why this file exists, and why it shells out to Node
---------------------------------------------------
`X-Device-Token` is an opaque `v3:` blob that only Tencent's TuringShield SDK can
mint. The SDK is a **N-API native module** (`turing_sdk.node` plus a vendor DLL),
so Python cannot load it: `ctypes` speaks C ABI, not N-API. The desktop app ships
a Node runtime and so does this machine, so the call goes through Node.

The one process boundary that matters: `require()` on a native module is
unrecoverable inside the caller. A missing DLL, a replaced DLL, an ABI mismatch,
or an `await` that never settles takes down whatever process loaded it. In a
subprocess each of those is one failed command whose exit code says why, and the
parent can kill it. That is the entire reason `worker.cjs` exists instead of
`require`-ing the SDK in-process.

Where the SDK comes from
------------------------
**We do not ship the SDK.** It is a closed-source vendor binary and part of the
desktop app's build output — redistributing it would turn "where did this come
from, which version, under what EULA" into a question every user answers alone.
The plugin uses the copy the user already has: if WorkBuddy Desktop is installed,
the SDK is inside it; if not, the real tier degrades to "send no device header",
which is what the tier-exclusivity rule already promises.

Discovery order (mirrors `dsh-connect-workbuddy/src/turing-sdk.ts`):

1. `WORKBUDDY_TURING_SDK_DIR` — explicit, skips discovery.
2. Search the desktop app's install shapes, first usable one wins:
   - Windows: `<install>\\resources\\app.asar.unpacked\\native\\turing-sdk`.
     The install directory comes from the default layouts (`%LOCALAPPDATA%`,
     `%ProgramFiles%`, `%ProgramFiles(x86)%` × `Programs\\WorkBuddy` and friends)
     **and the uninstall registry** — that registry hop is the only way to find an
     app installed on another drive, and without it "installed" looks identical to
     "not installed".
   - macOS: `<bundle>/Contents/Resources/app.asar.unpacked/native/turing-sdk`.
3. Nothing found → `missing`. The real tier sends no device header.

Usability is `build/Release/turing_sdk.node` existing, not just the parent
directory: a half-unpacked install (or one a security scanner has been through)
should be skipped rather than handed to a child process that cannot load it.
`missing` (not installed; the user can fix it by installing) and `error` (there
but broken; fixable) stay separate states for that reason.

Two rules that are not negotiable
---------------------------------
* **The environment handed to the child is a whitelist, never `os.environ`.** The
  parent environment holds this plugin's credentials and the user's config; a
  child that needs a network stack and a system DLL has no business seeing them.
* **The token never enters a log, an exception message, or a repr.** Only its
  length and its scheme prefix are ever reported — the length is how you tell
  "got the real thing" from "got an empty string", and it is not a secret.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


SDK_DIR_ENV = "WORKBUDDY_TURING_SDK_DIR"
SDK_ENABLED_ENV = "WORKBUDDY_DEVICE_SDK_ENABLED"

WORKER_FILE = "worker.cjs"
"""Shipped beside this module, loaded by the user's own Node runtime."""

BINDING_PARTS = ("build", "Release", "turing_sdk.node")

DEFAULT_CHANNEL_ID = "109144"
DEFAULT_PRODUCT_NAME = "WorkBuddy"
DEFAULT_PRODUCT_VERSION = "5.8.3"
"""`configure(channelId, productName, productVersion, keychainStorageEnabled)`.

These three are the desktop app's own registration, not a secret. The app passes
its real version; a stale default here still yields a token — the SDK uses them
to key its cache, not to authenticate.
"""

RUN_TIMEOUT_MS = 15_000
PROBE_TIMEOUT_MS = 6_000
"""`probe` answers in well under a second when the module loads; a slow answer
means the load is stuck, not that the machine is busy."""

TOKEN_TTL_MS = 10 * 60 * 1000
"""How long a fetched token is trusted.

The SDK's own blob is good for roughly ten minutes. Re-fetching on every request
would add seconds to each call for nothing.
"""

#: A failure is cached far shorter than a success — long enough that a broken install
#: does not pay `RUN_TIMEOUT_MS` on every single request, short enough that fixing the
#: install (or opening the desktop app) shows up within a minute.
FAILURE_TTL_MS = 60 * 1000

_ENV_WHITELIST = (
    "PATH", "SystemRoot", "windir", "TEMP", "TMP", "USERPROFILE", "HOME",
    "LOCALAPPDATA", "APPDATA", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "LANG", "LC_ALL",
)

_CACHE: dict[str, Any] = {"at": 0.0, "readout": None, "dir": ""}

# ---------------------------------------------------------------------------
# The host, in Node's spelling
# ---------------------------------------------------------------------------


def node_platform() -> str:
    """`sys.platform` the way Node and the SDK directory tree spell it.

    The two only diverge on Windows: Python says `win32`, which is a historical
    name unrelated to 32-bit. Cygwin is the one value Python reports that Node
    never does. Anything unrecognised is passed through rather than guessed —
    a wrong platform name is worse than an unfamiliar one.
    """
    return {"win32": "win32", "cygwin": "win32", "darwin": "darwin"}.get(
        sys.platform, sys.platform)


def node_arch() -> str:
    """`platform.machine()` in the vocabulary `win32-x64` uses.

    `AMD64`, `x86_64` and `x64` are three names for one thing, and the triple
    only ever uses the last. Without the mapping the same machine shows
    `win32-AMD64`, which reads as a different build next to the desktop app.
    """
    import platform as _platform

    machine = (_platform.machine() or "").lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86", "i386", "i686"):
        return "ia32"
    return machine or "unknown"


def bundle_id(platform: str | None = None, arch: str | None = None) -> str:
    """The displayed host triple, `win32-x64`.

    Display only — the SDK directory is **not** assembled from this (see
    `discover_dir`), because a bundle id names a host while the install layout
    is the app's business.
    """
    return f"{platform or node_platform()}-{arch or node_arch()}"


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

_WINDOWS_SUBDIRECTORIES: tuple[tuple[str, ...], ...] = (
    ("Programs", "WorkBuddy"),
    ("WorkBuddy",),
    ("Programs", "WorkBuddyAI"),
    ("WorkBuddyAI",),
)

_WINDOWS_EXE_NAMES = ("WorkBuddy.exe", "WorkBuddyAI.exe")

_MACOS_BUNDLES = ("WorkBuddy.app", "WorkBuddy AI.app")

_SDK_RELATIVE = ("resources", "app.asar.unpacked", "native", "turing-sdk")


def _exists(path: str) -> bool:
    return Path(path).exists()


def has_binding(sdk_dir: str, exists=_exists) -> bool:
    """Whether this directory holds a *loadable* SDK, not merely a folder.

    Checks the native module itself. A truncated unpack leaves the directory
    behind with nothing usable in it, and handing that to the worker yields
    `load-failed` — technically honest, but it reads to the user as "the SDK is
    broken" when the truth is "this install is incomplete".
    """
    return exists(os.path.join(sdk_dir, *BINDING_PARTS))


def _windows_registry_install_dirs(platform: str | None = None) -> list[str]:
    """Install directories named by the app's own uninstall registration.

    Read because the default layouts only describe a default install. An app on
    a second drive (`E:\\workbuddy`) is installed and signed in while every
    candidate path misses — and a miss here surfaces as "SDK not found", which
    reads as "you have not installed it".

    All three uninstall views are tried because the hive follows how the app was
    installed: per-user under `HKCU`, machine-wide under `HKLM`, 32-bit
    machine-wide under `WOW6432Node`. A hive that does not exist is the normal
    case on a machine without the app, not an error.
    """
    if (platform or node_platform()) != "win32":
        return []
    try:
        import winreg  # noqa: PLC0415 - Windows-only import
    except ImportError:  # pragma: no cover - non-Windows
        return []

    roots = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    found: list[str] = []
    for hive, root in roots:
        try:
            listing = winreg.OpenKey(hive, root)
        except OSError:
            continue
        with listing:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(listing, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(listing, name) as entry:
                        display, _ = winreg.QueryValueEx(entry, "DisplayName")
                except OSError:
                    continue
                if not isinstance(display, str) or "WorkBuddy" not in display:
                    continue
                # `DisplayIcon` names the binary directly; `InstallLocation` is
                # the fallback for a registration that omits the icon, and is the
                # value the uninstaller itself is anchored to.
                try:
                    with winreg.OpenKey(listing, name) as entry:
                        icon, _ = winreg.QueryValueEx(entry, "DisplayIcon")
                except OSError:
                    icon = ""
                if isinstance(icon, str) and icon.strip():
                    candidate = icon.strip().strip('"').split(",")[0].strip()
                    if os.path.basename(candidate) in _WINDOWS_EXE_NAMES:
                        found.append(os.path.dirname(candidate))
                try:
                    with winreg.OpenKey(listing, name) as entry:
                        location, _ = winreg.QueryValueEx(entry, "InstallLocation")
                except OSError:
                    location = ""
                if isinstance(location, str) and location.strip():
                    found.append(location.strip().strip('"'))
    return found


def _windows_install_dirs(platform: str | None = None,
                          registry_dirs=None) -> list[str]:
    """Default layouts, then the uninstall registry.

    `registry_dirs` is injectable for the same reason DSH made its bundle reader
    injectable: the real registry reflects whether the host machine happens to
    have the app installed, so without a seam a test passes on a developer's
    machine (nothing on the default paths, then the registry saves it) and fails
    in CI (no registry entry either) — or the reverse, and both look like a bug
    in the discovery logic itself.
    """
    bases = [
        os.environ.get("LOCALAPPDATA", "").strip(),
        os.environ.get("ProgramFiles", "").strip(),
        os.environ.get("ProgramFiles(x86)", "").strip(),
    ]
    dirs: list[str] = []
    for base in bases:
        if not base:
            continue
        for subdirectory in _WINDOWS_SUBDIRECTORIES:
            dirs.append(os.path.join(base, *subdirectory))
    if registry_dirs is None:
        dirs.extend(_windows_registry_install_dirs(platform))
    else:
        dirs.extend(registry_dirs)
    return dirs


def _macos_bundle_executable(bundle: str) -> str:
    """The binary inside a `.app`, read from the bundle rather than assumed.

    Every Electron app's binary is called `Electron`, so the executable name
    cannot be derived from the bundle name. Read `CFBundleExecutable` from the
    plist; fall back to the conventional `Contents/MacOS/<name>` shape only when
    the plist cannot be parsed.
    """
    import plistlib  # noqa: PLC0415 - darwin-only path

    plist = os.path.join(bundle, "Contents", "Info.plist")
    try:
        with open(plist, "rb") as handle:
            meta = plistlib.load(handle)
        name = str(meta.get("CFBundleExecutable") or "").strip()
    except (OSError, ValueError, plistlib.InvalidFileException):
        name = ""
    if not name:
        name = os.path.splitext(os.path.basename(bundle))[0]
    return os.path.join(bundle, "Contents", "MacOS", name)


def _macos_install_dirs(home: str) -> list[str]:
    bundles: list[str] = []
    for name in _MACOS_BUNDLES:
        bundles.append(os.path.join("/Applications", name))
        bundles.append(os.path.join(home, "Applications", name))
    return [_macos_bundle_executable(bundle) for bundle in bundles]


def _sdk_dir_from_executable(executable: str, platform: str | None = None) -> str | None:
    """`<install>/resources/app.asar.unpacked/native/turing-sdk` for that binary.

    Uses the platform named by the *data* rather than the running host: the
    candidates are Windows paths by construction, and on any other host a
    host-flavoured join would build `C:\\dir/resources/...`, which never exists
    — a miss that is invisible because it surfaces as "SDK not found".
    """
    if (platform or node_platform()) == "win32":
        install = os.path.dirname(executable)
        return os.path.join(install, *_SDK_RELATIVE)
    contents = os.path.dirname(os.path.dirname(executable))
    bundle = os.path.dirname(contents)
    return os.path.join(bundle, "Contents", "Resources", *(
        "app.asar.unpacked", "native", "turing-sdk"))


def discover_dir(*, platform: str | None = None, home: str | None = None,
                 exists=_exists, registry_dirs=None) -> str:
    """The first usable SDK directory, or `""`.

    Order: explicit env override, then the desktop app's install shapes, then the
    uninstall registry on Windows. An empty answer is not a failure — it is the
    documented "no desktop app on this machine" state.

    `registry_dirs` is threaded through to `_windows_install_dirs` so a test can
    pin the whole search space; see the note there.
    """
    platform = platform or node_platform()
    explicit = os.environ.get(SDK_DIR_ENV, "").strip()
    if explicit:
        return explicit if exists(explicit) else ""

    home = home or os.path.expanduser("~")
    if platform == "win32":
        executables = [
            os.path.join(directory, name)
            for directory in _windows_install_dirs(platform, registry_dirs)
            for name in _WINDOWS_EXE_NAMES
        ]
    elif platform == "darwin":
        executables = _macos_install_dirs(home)
    else:
        executables = []

    seen: set[str] = set()
    for executable in executables:
        sdk_dir = _sdk_dir_from_executable(executable, platform)
        if sdk_dir is None or sdk_dir in seen:
            continue
        seen.add(sdk_dir)
        if has_binding(sdk_dir, exists):
            return sdk_dir
    return ""


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def worker_path() -> str:
    return str(Path(__file__).resolve().parent / "native" / "turing-sdk" / WORKER_FILE)


def _node_runtime(sdk_dir: str = "") -> tuple[str, dict[str, str]]:
    """The Node runtime the worker runs on, plus the env it needs to be one.

    Returns `("", {})` when there is none.

    Order, and why it is this order:

    1. `WORKBUDDY_NODE_BINARY` — explicit, and the escape hatch for a host whose
       node lives somewhere unusual.
    2. `node` on PATH — the ordinary developer machine.
    3. **The desktop app's own Electron binary.** This is the one that matters
       for distribution: the plugin's whole premise is "users have WorkBuddy
       Desktop installed", and Electron ships a full Node runtime inside
       `WorkBuddy.exe` — it just needs `ELECTRON_RUN_AS_NODE=1` to behave like
       `node` instead of opening a window. Without this step a user with the app
       installed and no separate Node install would see the SDK tier silently
       degrade to `no-node`, which reads as "this plugin is broken" when the
       requirement was met all along.

    `sys.executable` is deliberately never used: in a packaged app it is the app
    itself, not a script host.
    """
    override = os.environ.get("WORKBUDDY_NODE_BINARY", "").strip()
    if override and Path(override).exists():
        return override, {}

    found = shutil.which("node")
    if found:
        return found, {}

    # The app's own runtime. `sdk_dir` locates the install; from
    # `<install>/resources/app.asar.unpacked/native/turing-sdk` the executable is
    # four levels up.
    executable = _app_executable_from_sdk_dir(sdk_dir)
    if executable and Path(executable).exists():
        return executable, {"ELECTRON_RUN_AS_NODE": "1"}
    # No SDK dir to anchor on: look for the install directory itself.
    for candidate in _app_executables():
        if Path(candidate).exists():
            return candidate, {"ELECTRON_RUN_AS_NODE": "1"}
    return "", {}


def _app_executable_from_sdk_dir(sdk_dir: str) -> str:
    """`<install>` from an SDK path, then the executable inside it.

    Walking up rather than string-replacing `resources`: an SDK dir may be
    overridden to somewhere else entirely, and a `str.replace` on a path that
    does not contain the marker would silently produce a bogus path.
    """
    if not sdk_dir:
        return ""
    marker = os.path.join("resources", "app.asar.unpacked")
    normalised = os.path.normpath(sdk_dir)
    index = normalised.find(marker)
    if index <= 0:
        return ""
    install = normalised[:index].rstrip("\\/")
    for name in _WINDOWS_EXE_NAMES:
        candidate = os.path.join(install, name)
        if Path(candidate).exists():
            return candidate
    return ""


def _app_executables(platform: str | None = None, home: str | None = None) -> list[str]:
    """Installed desktop-app binaries, in the same order as the SDK search."""
    platform = platform or node_platform()
    if platform == "win32":
        return [
            os.path.join(directory, name)
            for directory in _windows_install_dirs(platform)
            for name in _WINDOWS_EXE_NAMES
        ]
    if platform == "darwin":
        return _macos_install_dirs(home or os.path.expanduser("~"))
    return []


def _child_env(sdk_dir: str, *, timeout_ms: int, channel_id: str,
               product_name: str, product_version: str,
               keychain_storage: bool) -> dict[str, str]:
    """A whitelist, never `os.environ`.

    The parent environment holds this plugin's credentials and the user's
    config. A child that needs a network stack and a system DLL has no business
    seeing either.
    """
    env = {
        "TURING_SDK_DIR": sdk_dir,
        "TURING_CHANNEL_ID": channel_id,
        "TURING_PRODUCT_NAME": product_name,
        "TURING_PRODUCT_VERSION": product_version,
        "TURING_TIMEOUT_MS": str(timeout_ms),
        # Always an explicit boolean: macOS's binding rejects anything else with
        # `keychainStorageEnabled must be a boolean`, and the extra argument is
        # harmless on Windows.
        "TURING_KEYCHAIN_STORAGE": "1" if keychain_storage else "0",
    }
    for name in _ENV_WHITELIST:
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    return env


def _parse_answer(stdout: str) -> dict[str, Any]:
    """One JSON object, the last non-empty line. Anything else is a failure.

    The worker writes a single line and always flushes before exiting, but a
    crashed runtime can still leave a partial line on stdout; reading the last
    complete object is how a stack trace above it stops mattering.
    """
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def run_worker(mode: str, *, sdk_dir: str, timeout_ms: int = RUN_TIMEOUT_MS,
               channel_id: str = DEFAULT_CHANNEL_ID,
               product_name: str = DEFAULT_PRODUCT_NAME,
               product_version: str = DEFAULT_PRODUCT_VERSION,
               keychain_storage: bool = False) -> dict[str, Any]:
    """Run `worker.cjs` once and return its answer.

    Never raises for an SDK-side problem: a missing runtime, a hung child, a
    non-zero exit and a malformed answer all come back as `{"ok": False, ...}`
    with a structured `reason`. The caller decides what to do about it, and "the
    device header is unavailable" must never become "the plugin crashed".
    """
    if not sdk_dir:
        return {"ok": False, "reason": "no-dir", "message": "SDK 目录未知"}

    runtime, runtime_env = _node_runtime(sdk_dir)
    if not runtime:
        return {"ok": False, "reason": "no-node",
                "message": "本机找不到 Node 运行时（PATH 上没有 node，也没找到桌面端）"}

    worker = worker_path()
    if not Path(worker).exists():
        return {"ok": False, "reason": "no-worker", "message": f"缺少 {WORKER_FILE}"}

    env = _child_env(sdk_dir, timeout_ms=timeout_ms, channel_id=channel_id,
                     product_name=product_name, product_version=product_version,
                     keychain_storage=keychain_storage)
    env.update(runtime_env)
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [runtime, worker, mode],
            env=env,
            capture_output=True,
            text=True,
            timeout=max(1.0, timeout_ms / 1000.0),
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        # The child is killed by `run`; say so rather than leaking a traceback.
        return {"ok": False, "reason": "timeout",
                "message": f"{mode} 在 {timeout_ms}ms 内没有回答"}
    except OSError as exc:
        return {"ok": False, "reason": "spawn-failed", "message": str(exc)}

    answer = _parse_answer(completed.stdout)
    if not answer:
        # Deliberately does not echo stderr wholesale: the worker is written not
        # to put secrets there, but this module cannot audit that, and a token in
        # a log is unrecoverable.
        tail = (completed.stderr or "").strip().splitlines()[-1:] or [""]
        return {"ok": False, "reason": "no-answer",
                "message": tail[0][:200] or f"退出码 {completed.returncode}"}
    answer.setdefault("ok", completed.returncode == 0)
    return answer


def probe(*, sdk_dir: str = "", allow_disabled: bool = False,
          registry_dirs=None) -> dict[str, Any]:
    """Ask the SDK whether it can do anything on this host.

    Answers `state` as one of the three the panel needs to tell apart:
    `ready` (loads and is supported), `missing` (no desktop app to find), and
    `error` (there but not loadable), plus `disabled` when the switch is off.

    `allow_disabled` exists for the test suite and for callers that have already
    made the switch decision: without it, every case here would report
    `disabled` on any machine where the user happens to have the switch off, and
    the three states under test would be unreachable.
    """
    if not allow_disabled and not enabled():
        return {"state": "disabled", "reason": "已在设置里关闭",
                "bundle": bundle_id(), "dir": ""}

    directory = sdk_dir or discover_dir(registry_dirs=registry_dirs)
    if not directory:
        return {"state": "missing", "reason": "未在本机找到已安装的 WorkBuddy 桌面端 SDK",
                "bundle": bundle_id(), "dir": ""}
    if not has_binding(directory):
        return {"state": "error", "reason": "目录存在，但里面没有可加载的原生模块",
                "bundle": bundle_id(), "dir": directory}

    answer = run_worker("probe", sdk_dir=directory, timeout_ms=PROBE_TIMEOUT_MS,
                        keychain_storage=False)
    if not answer.get("ok"):
        return {"state": "error",
                "reason": str(answer.get("message") or answer.get("reason") or "加载失败"),
                "bundle": bundle_id(), "dir": directory}
    if answer.get("supported") is not True:
        return {"state": "error",
                "reason": str(answer.get("loadError") or "这个平台不受 SDK 支持"),
                "bundle": bundle_id(), "dir": directory}
    return {"state": "ready", "reason": "", "bundle": bundle_id(), "dir": directory,
            "node": str(answer.get("node") or "")}


# ---------------------------------------------------------------------------
# Token
# ---------------------------------------------------------------------------


def mask(token: str) -> str:
    """Keep the scheme marker, star out the payload.

    `v3:` is a format label, not content — the same way `Bearer` is. Everything
    after it is the secret.
    """
    if not token:
        return ""
    colon = token.find(":")
    prefix = token[:colon + 1] if 0 < colon <= 8 else ""
    return f"{prefix}{'*' * 16}"


def _cache_ttl_ms(readout: dict[str, Any]) -> int:
    """How long this particular readout stays usable, in ms.

    A success is good for the full `TOKEN_TTL_MS`. A FAILURE is good for
    `FAILURE_TTL_MS` only — and this is the part that used to be broken: the old code
    cached the failure row but only honoured the cache when `state == ok`, so every
    request after a failure ran the worker again. With `RUN_TIMEOUT_MS` at 15s and the
    device tier sitting in the request path, a broken install turned into a 15-second
    stall on EVERY request while the comment above it promised a short cache.

    The stamp is written normally now; the shorter window comes from here, not from a
    back-dated timestamp that only the stale-prone reader could interpret.
    """
    return FAILURE_TTL_MS if readout.get("state") != "ok" else TOKEN_TTL_MS


def read_token(*, force: bool = False, sdk_dir: str = "") -> dict[str, Any]:
    """A device token, cached for `TOKEN_TTL_MS` (a failure for `FAILURE_TTL_MS`).

    Returns `state` in `{ok, disabled, missing, error}`. `reason` is a phrase
    safe for the UI: it never contains the token, only what went wrong.
    """
    if not enabled():
        return {"state": "disabled", "reason": "已在设置里关闭"}

    now = time.time()
    cached = _CACHE.get("readout")
    directory = sdk_dir or _CACHE.get("dir") or ""
    if not force and isinstance(cached, dict) and (now - _CACHE.get("at", 0)) * 1000 < _cache_ttl_ms(cached):
        return cached

    directory = directory or discover_dir()
    if not directory:
        readout = {"state": "missing", "reason": "未在本机找到已安装的 WorkBuddy 桌面端 SDK"}
        _CACHE.update({"at": now, "readout": readout, "dir": ""})
        return readout

    started = time.time()
    answer = run_worker("token", sdk_dir=directory, timeout_ms=RUN_TIMEOUT_MS,
                        keychain_storage=False)
    token = str(answer.get("token") or "").strip()
    if answer.get("ok") and token:
        readout = {
            "state": "ok",
            "token": token,
            "masked": mask(token),
            "length": len(token),
            "path": directory,
            "ageMs": 0,
            "fetchedAtMs": int(now * 1000),
            "ms": int((time.time() - started) * 1000),
        }
        _CACHE.update({"at": now, "readout": readout, "dir": directory})
        return readout

    readout = {
        "state": "error",
        "reason": str(answer.get("message") or answer.get("reason") or "取不到设备 token"),
        "path": directory,
    }
    # A failure is cached too — see `_cache_ttl_ms`, which picks the shorter window.
    # The stamp is the real time: back-dating it so a reader could subtract its way to
    # the right TTL is what made this unenforceable in the first place.
    _CACHE.update({"at": now, "readout": readout, "dir": directory})
    return readout


def clear_cache() -> None:
    """Drop the cached token. For tests and for a settings change."""
    _CACHE.update({"at": 0.0, "readout": None, "dir": ""})


def enabled() -> bool:
    """Whether device headers may be sent, asked of the one reader that owns it.

    Delegates to `device.enabled()` rather than reading the settings file again:
    two functions answering this question will eventually disagree, and then the
    panel shows one state while the request path does another. Imported lazily
    because `device.py` imports this module.

    `device.enabled()` treats a missing key as ON. Inheriting that is deliberate
    — the setting is the SDK directory and the fallback policy; a machine with no
    desktop app still resolves to `missing`, which is the honest answer.
    """
    try:
        import device as device_module  # noqa: PLC0415 - circular by construction

        return bool(device_module.enabled())
    except Exception:  # noqa: BLE001 - an unreadable settings file keeps the default
        raw = os.environ.get(SDK_ENABLED_ENV, "").strip().lower()
        return raw not in ("0", "false", "no")


def report() -> dict[str, Any]:
    """Everything the SDK panel shows, from this one producer.

    One function so the panel cannot read a different truth than the request
    path does: `state`, the host triple, the runtime that would be used, the
    resolved directory, and — when one exists — a masked token.
    """
    import platform as _platform

    checked = probe()
    directory = checked.get("dir") or ""
    token = read_token() if checked.get("state") == "ready" else {"state": checked["state"]}
    runtime = f"python {_platform.python_version()}"
    node = checked.get("node") or ""
    return {
        "state": checked["state"],
        "bundle": checked["bundle"],
        "path": directory,
        "platform": node_platform(),
        "arch": node_arch(),
        "runtime": runtime,
        "node": node,
        "reason": checked.get("reason", ""),
        "token": {
            "state": token.get("state"),
            "masked": token.get("masked", ""),
            "length": token.get("length", 0),
            "fetchedAtMs": token.get("fetchedAtMs"),
            "path": token.get("path", directory),
            "reason": token.get("reason", ""),
        },
    }
