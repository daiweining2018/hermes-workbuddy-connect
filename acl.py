"""Keep the credential files readable by this account and nobody else.

`~/.workbuddy2api` holds the account tokens, the shim token and the device salt.
On Windows those files inherit the ACL of the user profile, which on a machine
with more than one account — or one shared login — means "readable by whoever
else is here". The tokens are live: anyone who can read them can spend the
account.

Two rules shape this module:

* **Never lock the owner out.** The grant for the current user is applied BEFORE
  anything is removed, and the file is read back afterwards. A hardening pass
  that leaves a credential unreadable has broken the product to protect it.
* **Name groups by SID, not by name.** `Everyone` / `Users` / `Authenticated
  Users` are localised; `*S-1-1-0` and friends are not, so the same command
  works on a Chinese, English or German Windows.
"""

from __future__ import annotations

import locale
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

# Well-known SIDs, locale-independent.
SID_EVERYONE = "*S-1-1-0"
SID_USERS = "*S-1-5-32-545"
SID_AUTHENTICATED = "*S-1-5-11"
SID_SYSTEM = "*S-1-5-18"
SID_ADMINS = "*S-1-5-32-544"

BROAD = (SID_EVERYONE, SID_USERS, SID_AUTHENTICATED)

#: How a broad group can appear in `icacls` output. Both spellings are needed: the
#: tool prints the resolved account name when it can, and the raw SID when it cannot
#: (a domain that is offline, a locale whose group name has no mapping). Matching
#: only the English names meant a widened file could be reported as protected.
BROAD_MARKERS = (
    "Everyone", "BUILTIN\\Users", "NT AUTHORITY\\Authenticated Users",
    "Authenticated Users", "\\Users:",
    "S-1-1-0", "S-1-5-32-545", "S-1-5-11",
)

#: `_user_sid()`'s memo. `whoami` is ~20 ms and this module runs on every
#: credential write, so resolving once per process is the difference between a
#: hardening pass that is invisible and one that is felt.
_USER_SID_CACHE: dict[str, str] = {}

#: Directories already hardened by `protect_directory`, keyed by path.
_PROTECTED_DIRS: dict[str, dict[str, Any]] = {}


def root() -> Path:
    return Path.home() / ".workbuddy2api"


def targets(base: Path | None = None) -> list[Path]:
    """Every file worth protecting, existing only.

    Accounts are included because that is where `auth.accessToken` lives; the
    shim token because it is the key to the local proxy; the salt because it
    derives the device ids the upstream sees.
    """
    base = base or root()
    if not base.exists():
        return []
    out: list[Path] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() in {".json", ".jsonl", ".token"} or path.name in {
            "shim-token", ".workbuddy-device.json", "settings.json"
        }:
            out.append(path)
    return out


def _decode(raw: bytes) -> str:
    """icacls speaks the console codepage, not UTF-8 (GBK on a Chinese Windows).

    Decoding in `text=True` mode raises inside subprocess' reader thread, which
    is reported as a traceback and a None stdout rather than an error we can
    handle — so decode the bytes ourselves, and never let a mojibake line look
    like a failure.
    """
    for encoding in (locale.getpreferredencoding(False), "utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _run(args: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(args, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return done.returncode, _decode(done.stdout or b"") + _decode(done.stderr or b"")


def _user_sid() -> str:
    """The current user's SID, in the `*S-…` form `icacls` accepts.

    Granting by SID rather than by name is what upstream does after issue #199:
    a bare `USERNAME` is ambiguous on a domain-joined machine (a local account and
    a domain account can share a name), and the grant is the one thing that must
    never land on the wrong principal. Resolved once per process — `whoami` costs
    ~20 ms and this runs on the credential-write path.
    """
    cached = _USER_SID_CACHE.get("value")
    if cached is not None:
        return cached
    sid = ""
    try:
        done = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"],
                              capture_output=True, timeout=10)
        text = _decode(done.stdout or b"").strip()
        # "domain\\user","S-1-5-21-..."
        fields = [part.strip().strip('"') for part in text.split(",")]
        for field in reversed(fields):
            if field.upper().startswith("S-1-"):
                sid = "*" + field
                break
    except (OSError, subprocess.SubprocessError):
        sid = ""
    if not sid:
        user = os.environ.get("USERNAME") or ""
        sid = user  # last resort: the name, which still beats refusing to harden
    _USER_SID_CACHE["value"] = sid
    return sid


def _readable(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            fh.read(1)
        return True
    except OSError:
        return False


def acl(path: Path) -> str:
    """Current ACL, as icacls prints it (empty string off Windows)."""
    if os.name != "nt":
        return oct(path.stat().st_mode & 0o777)
    code, out = _run(["icacls", str(path)])
    return out.strip() if code == 0 else f"icacls failed: {out.strip()[:120]}"


def _broad_entries(text: str) -> list[str]:
    """Which broad groups still have an ACE, by whatever spelling icacls printed."""
    return [name for name in BROAD_MARKERS if name in text]


def harden(path: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Tighten one file. Returns what was done, not what was intended."""
    result: dict[str, Any] = {"path": str(path), "ok": False, "steps": []}
    if not path.exists():
        result["error"] = "missing"
        return result

    if os.name != "nt":
        mode = 0o600
        if not dry_run:
            path.chmod(mode)
        result.update({"ok": True, "steps": [f"chmod {oct(mode)}"]})
        return result

    user = _user_sid()
    if not user:
        result["error"] = "USERNAME 未设置，无法确认所有者，跳过"
        return result

    plan = [
        # ONE call, and the order inside it is the whole fix. `/inheritance:r` drops
        # the inherited ACEs — that is what removes the `Everyone: (F)` arriving from
        # the user profile — while `/grant:r` replaces this user's own ACE. Granting
        # and removing as two separate calls (what this used to do) cannot work:
        # `/remove:g *S-1-1-0` does not touch an INHERITED ACE, so the file kept
        # Everyone access and `broad_left` was the only thing that noticed.
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
    ]
    if dry_run:
        result.update({"ok": True, "dry": True, "steps": [" ".join(p) for p in plan]})
        return result

    for args in plan:
        code, out = _run(args)
        result["steps"].append(f"{'ok ' if code == 0 else 'FAIL'} {' '.join(args[1:])}"
                              + ("" if code == 0 else f" -> {out.strip()[:120]}"))

    if not _readable(path):
        # Put access back rather than leave a credential nobody can read.
        _run(["icacls", str(path), "/grant", f"{user}:(F)"])
        result["error"] = "加固后不可读，已重新授权给当前用户"
        result["ok"] = _readable(path)
        return result

    text = acl(path)
    result["broad_left"] = _broad_entries(text)
    result["ok"] = not result["broad_left"]
    return result


def harden_all(base: Path | None = None, *, dry_run: bool = False) -> dict[str, Any]:
    """Harden every credential/state file under the bridge dir."""
    files = targets(base)
    if os.name != "nt":
        results = [harden(path, dry_run=dry_run) for path in files]
    else:
        results = [harden(path, dry_run=dry_run) for path in files]
    return {
        "ok": all(row.get("ok") for row in results) if results else True,
        "count": len(results),
        "files": results,
    }


def summary(report: dict[str, Any]) -> str:
    """One line for the CLI: what is still readable by everyone."""
    if not report.get("files"):
        return "没有需要加固的文件"
    bad = [row["path"] for row in report["files"] if not row.get("ok")]
    if not bad:
        return f"{report['count']} 个文件已只对当前账号开放"
    return f"{report['count']} 个文件中 {len(bad)} 个仍有宽泛授权：" + ", ".join(
        Path(p).name for p in bad[:4]
    )


if __name__ == "__main__":  # pragma: no cover - manual use
    dry = "--dry-run" in sys.argv
    print(summary(harden_all(dry_run=dry)))


def protect_directory(directory: Path | str) -> dict[str, Any]:
    """Harden a credential directory once per process, before anything is written.

    ORDER MATTERS (upstream issue #183). `state_files.write_json` commits by creating
    a temp file and renaming it over the target, so an ACL applied to the FILE
    afterwards leaves a window in which a plaintext token sits in a file nobody
    hardened — and a crash between the two leaves it there for good. Hardening the
    DIRECTORY first means the replacement file inherits the restricted ACEs at
    creation, so there is never an unhardened moment.

    Memoised: `whoami` + `icacls` is ~40 ms and this runs on every credential write,
    which the startup roster refresh races. A refusal is remembered too, so a path
    that must not be hardened is not retried on every save.
    """
    key = str(Path(directory))
    cached = _PROTECTED_DIRS.get(key)
    if cached is not None:
        return cached
    result: dict[str, Any] = {"ok": False, "path": key}
    refusal = _refuse_unsafe_root(Path(key))
    if refusal:
        result["refused"] = True
        result["error"] = refusal
        _PROTECTED_DIRS[key] = result
        return result
    if os.name != "nt":
        try:
            Path(key).mkdir(parents=True, exist_ok=True)
            Path(key).chmod(0o700)
            result["ok"] = True
        except OSError as exc:
            result["error"] = str(exc)
        _PROTECTED_DIRS[key] = result
        return result
    user = _user_sid()
    if not user:
        result["error"] = "USERNAME 未设置，无法确认所有者"
        _PROTECTED_DIRS[key] = result
        return result
    try:
        Path(key).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["error"] = str(exc)
        _PROTECTED_DIRS[key] = result
        return result
    # `/remove:g` after `/grant:r` in ONE call: an inherited `Everyone` is not removed
    # by `/remove:g` on its own, and `/inheritance:r` is what actually drops it.
    code, out = _run(["icacls", key, "/inheritance:r",
                      "/grant:r", f"{user}:(OI)(CI)F", "/remove:g", *BROAD])
    if code != 0:
        result["error"] = out.strip()[-300:]
    else:
        result["ok"] = not _broad_entries(acl(Path(key)))
        if not result["ok"]:
            result["error"] = "目录上仍有宽泛授权"
    _PROTECTED_DIRS[key] = result
    return result


def _refuse_unsafe_root(directory: Path) -> str:
    """Why `directory` must NOT be hardened, or "" when it is safe.

    `/inheritance:r` drops the inherited ACEs, and every child that relied on that
    inheritance loses access with them. Applied to the user's home — or to an
    ancestor of it — that locks the owner out of their whole profile, which is the
    one mistake here that cannot be undone from inside the program. Upstream hit
    exactly this (issue #208: `EPERM: scandir '<home>/attachments'` after the
    plugin hardened the harness home) and refuses by equality AND by containment,
    case-insensitively because Windows paths are case-insensitive. A false positive
    only skips a hardening; a false negative destroys the home.
    """
    try:
        target = Path(directory).resolve()
    except OSError:
        return f"无法解析 {directory}，不能确认它安全，跳过"
    home = Path.home().resolve()
    folded_home = f"{str(home).lower()}{os.sep}"
    folded_target = f"{str(target).lower()}{os.sep}"
    if folded_target == folded_home:
        return f"拒绝加固用户主目录本身（{home}）：/inheritance:r 会剥掉它下面所有目录继承的权限"
    if folded_home.startswith(folded_target):
        return f"拒绝加固 {target}：它是用户主目录的上层，剥掉继承权限会毁掉整个用户配置"
    return ""


def harden_tree(root: Path | None = None, *, dry_run: bool = False) -> dict[str, Any]:
    """Harden the credential directory itself, then every file in it.

    Files alone are not enough: a child keeps whatever it inherits, so the
    directory has to stop inheriting too, otherwise the next account file the
    bridge writes is readable by Everyone again.

    TWO PASSES, and `/T` is deliberately absent. Measured on this host:
    `icacls <dir> /inheritance:r /grant:r "<user>:(OI)(CI)F" /T` blanks the DACL of
    every file it walks — the files end up with no ACEs at all and cannot be read
    back, so hardening a tree that way DESTROYS the credentials it was protecting.
    Upstream records the same measurement (`windows-acl.ts`: "WHY NOT `icacls /T`").
    The working shape is: the directory with `(OI)(CI)` so children created later
    inherit correctly, then each existing file with a plain `(F)` grant.
    """
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    if not base.is_dir():
        return {"ok": False, "error": f"目录不存在：{base}"}
    refusal = _refuse_unsafe_root(base)
    if refusal:
        return {"ok": False, "refused": True, "error": refusal, "root": str(base)}
    files = targets(base)
    if dry_run:
        return {"ok": True, "dry": True, "root": str(base), "files": len(files), "changed": []}

    user = _user_sid()
    if os.name == "nt" and not user:
        return {"ok": False, "error": "USERNAME 未设置，无法确认所有者"}

    changed: list[str] = []
    failures: list[dict[str, str]] = []

    if os.name == "nt":
        code, out = _run(["icacls", str(base), "/inheritance:r",
                          "/grant:r", f"{user}:(OI)(CI)F", "/remove:g", *BROAD])
        if code == 0:
            changed.append(str(base))
        else:
            failures.append({"path": str(base), "output": out.strip()[-400:]})

    for path in files:
        result = harden(path)
        if result.get("ok"):
            changed.append(str(path))
        else:
            failures.append({"path": str(path), "output": str(result.get("error") or result.get("steps"))[:400]})

    unreadable = [str(path) for path in files if not _readable(path)]
    broad = broad_entries(base) if os.name == "nt" else []
    return {
        "ok": not failures and not broad and not unreadable,
        "root": str(base),
        "changed": changed,
        "failures": failures,
        "unreadable": unreadable,
        "broad_left": broad,
    }


def broad_entries(path: Path) -> list[str]:
    """Any remaining Everyone / Users / Authenticated Users ACE under `path`.

    Read-only, so `/T` is safe here (the DACL-blanking defect is specific to
    `/T` combined with a grant spec). Both the localised names and the raw SIDs
    are matched, because `icacls` prints whichever it can resolve — on a machine
    whose display language has no mapping for a group, only the SID appears, and
    matching names alone reported such a file as protected.
    """
    code, out = _run(["icacls", str(path), "/T", "/C", "/Q"])
    if code != 0:
        return []
    hits: list[str] = []
    for line in out.splitlines():
        if any(marker in line for marker in BROAD_MARKERS):
            if "CodexSandboxUsers" in line:
                continue
            hits.append(line.strip())
    return hits
