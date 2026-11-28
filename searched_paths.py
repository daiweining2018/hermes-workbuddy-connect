"""The signed-out card's probed-path list (port of `searched-paths.ts`).

## The rule this module exists for

`missing` is the normal state of most candidates on any machine — the app writes one
file while the platform offers several directories — so it is the one reason hidden by
default. Everything else is a real finding: present but unreadable, present but not a
credential, present and encrypted without a key, or readable but belonging to the other
region.

`encrypted` matters most: the user is very likely signed in already and the plugin
simply cannot open the token fields. "Sign in again" is the one action that cannot help,
so this reason is never hidden behind a toggle.

`wrong-region` is equally actionable: the sign-in is real and readable, it just belongs
to the other tab. Hidden among the absences it would read as "nothing here", when it is
in fact the whole explanation and the cheapest fix.

## Order

Within each group the Host's probe order is preserved: it is meaningful (the live file
before its timestamped backups).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

#: Reasons that explain a failure, as opposed to merely recording an absence.
INTERESTING_REASONS = ("encrypted", "invalid", "unreadable", "wrong-region")

REASON_LABELS = {
    "ok": "可用",
    "missing": "不存在",
    "unreadable": "无法读取",
    "invalid": "不是有效凭据",
    "encrypted": "已加密，缺少密钥",
    "wrong-region": "属于另一个区域",
}

SOURCE_LABELS = {"desktop": "桌面端", "dsh": "插件"}


def searched_view(items: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Partition one region's probe failures for display."""
    rows = [item for item in (items or []) if isinstance(item, dict)]
    interesting = [item for item in rows if item.get("reason") in INTERESTING_REASONS]
    missing = [item for item in rows if item.get("reason") not in INTERESTING_REASONS]
    return {
        "interesting": interesting,
        "missing": missing,
        # When nothing interesting was found the absent list IS the explanation, so it
        # opens directly instead of hiding the whole answer behind a second click.
        "missingOpen": len(interesting) == 0,
        "total": len(rows),
    }


def reason_label(reason: str) -> str:
    return REASON_LABELS.get(reason, REASON_LABELS["invalid"])


def reason_line(item: dict[str, Any]) -> str:
    """One entry's cause line: which store the path belongs to, and why it failed.

    The source matters because the two are fixed differently — a desktop-app path is
    about the app's installation and sign-in, a plugin-owned copy is about the plugin's
    own storage.
    """
    source = SOURCE_LABELS.get(str(item.get("source") or ""), "插件")
    return f"{source} · {reason_label(str(item.get('reason') or ''))}"


def signed_out_notice(view: dict[str, Any]) -> str:
    """The paragraph above the list.

    The card used to say the same thing twice: the resolve error enumerated every path
    it tried, and the list below enumerated the same paths with better reasons. The
    rule is: the paragraph states the situation, the list supplies the detail.
    """
    if view.get("interesting"):
        return "没有可用的登录凭据，但下面这些路径值得看一眼——原因已经写在每一行。"
    if view.get("total"):
        return "没有找到登录凭据。下面列出了探测过的路径，可以把插件指向别处。"
    return "没有找到登录凭据，也没有探测到任何候选路径。"


# --------------------------------------------------------------------- probing


def _candidate_paths() -> list[tuple[str, Path]]:
    """Where a credential could live on this machine, in probe order.

    Only paths we can actually reason about: the plugin's own store, and the desktop
    app's session file (which we cannot decrypt — hence the `encrypted` reason rather
    than pretending it is missing).
    """
    home = Path.home()
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else home / ".workbuddy2api"
    return [
        ("dsh", base / "direct-accounts.json"),
        ("dsh", base / "accounts"),
        ("desktop", home / ".codebuddy-session.json"),
        ("desktop", home / ".codebuddy-global-session.json"),
    ]


def probe_paths(region: str = "cn") -> dict[str, Any]:
    """Probe every candidate and report why each one is not usable.

    Never raises: a probe is a diagnostic, and a diagnostic that throws is worse than
    one that says "unreadable".
    """
    import json

    items: list[dict[str, Any]] = []
    for source, path in _candidate_paths():
        entry: dict[str, Any] = {"path": str(path), "source": source}
        if not path.exists():
            entry["reason"] = "missing"
        elif path.is_dir():
            try:
                usable = [p for p in path.glob("account-*.json") if p.is_file()]
            except OSError:
                entry["reason"] = "unreadable"
            else:
                # 有账号文件就是可用存储；判区域要看里面的凭据，不是看目录存在。
                entry["reason"] = "invalid" if not usable else "ok"
        else:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                entry["reason"] = "unreadable"
            except UnicodeDecodeError:
                # A binary blob here is the encrypted desktop store: readable bytes,
                # unopenable token fields.
                entry["reason"] = "encrypted"
            else:
                try:
                    doc = json.loads(text)
                except ValueError:
                    entry["reason"] = "encrypted" if text[:1] not in "{[ " else "invalid"
                else:
                    auth = doc.get("auth") if isinstance(doc, dict) else None
                    token = (auth or {}).get("accessToken") if isinstance(auth, dict) else None
                    entry["reason"] = "missing" if not token else "ok"
                    if entry["reason"] == "ok":
                        backend = str((doc or {}).get("backend") or "domestic")
                        if (backend == "global") != (region == "global"):
                            entry["reason"] = "wrong-region"
        entry["reasonLabel"] = reason_label(entry["reason"])
        entry["sourceLabel"] = SOURCE_LABELS.get(source, "插件")
        items.append(entry)

    view = searched_view(items)
    return {"ok": True, "region": region, "items": items, "view": view,
            "notice": signed_out_notice(view)}
