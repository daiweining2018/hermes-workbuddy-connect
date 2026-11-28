"""自有凭据：种入、续期、存储。对应"不依赖桥接"的第一步。

锚点是桥接源码里那一次真实的续期调用（`codebuddy_client_demo.py:_refresh_locked`）：
POST `{endpoint}/v2/plugin/auth/token/refresh`，用 `X-Refresh-Token` 头，应答双层 data。
这里用假的 HTTP 层验证我们照这个契约说话，不需要真账号。
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import credentials  # noqa: E402


PASSED: list[str] = []
SECRET = "tok-access-do-not-print"
REFRESH = "tok-refresh-do-not-print"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._body = json.dumps(payload).encode()
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def with_state(test):
    """每个用例一个干净的 state 目录（凭据目录 = <tmp>/accounts）。"""

    def wrapper():
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["WORKBUDDY_STATE_DIR"] = tmp
            try:
                test(Path(tmp))
            finally:
                os.environ.pop("WORKBUDDY_STATE_DIR", None)

    wrapper.__name__ = test.__name__
    return wrapper


def write_bridge_account(directory: Path, *, uid: str = "u1", uin: str = "10001",
                         backend: str = "domestic", token: str = SECRET,
                         refresh: str = REFRESH, expires_in: int = 86400) -> None:
    accounts = directory / "accounts"
    accounts.mkdir(parents=True, exist_ok=True)
    doc = {
        "auth": {"accessToken": token, "refreshToken": refresh, "expiresIn": expires_in,
                 "domain": "www.codebuddy.cn"},
        "account": {"uid": uid, "uin": uin, "nickname": "甲"},
        "backend": backend,
        "endpoint": "https://copilot.tencent.com",
        "machineId": "m" * 36,
    }
    (accounts / f"account-acct_{uid}.json").write_text(json.dumps(doc), encoding="utf-8")


@with_state
def test_seed_imports_bridge_files(tmp: Path) -> None:
    write_bridge_account(tmp, uid="u1", uin="10001")
    write_bridge_account(tmp, uid="u2", uin="10002")
    result = credentials.seed()
    check("seed ok", result["ok"] is True, str(result))
    check("seeded two", result["seeded"] == 2, str(result))
    entries = credentials.load()
    check("store has two", len(entries) == 2, str(len(entries)))
    check("token copied", entries[0]["auth"]["accessToken"] == SECRET)
    check("expiry estimated", entries[0]["auth"]["expiresAt"] > time.time())
    check("id prefers uin", entries[0]["id"] in {"10001", "10002"}, entries[0]["id"])


@with_state
def test_seed_is_idempotent(tmp: Path) -> None:
    write_bridge_account(tmp)
    credentials.seed()
    again = credentials.seed()
    check("second seed does nothing", again["seeded"] == 0 and "already" in again["reason"], str(again))
    check("store unchanged", len(credentials.load()) == 1)


@with_state
def test_describe_never_leaks_a_token(tmp: Path) -> None:
    write_bridge_account(tmp)
    credentials.seed()
    text = credentials.describe()
    check("describe hides access token", SECRET not in text, text)
    check("describe hides refresh token", REFRESH not in text, text)
    check("describe mentions the count", "国内 1" in text, text)


@with_state
def test_needs_refresh_uses_the_expiry_it_has(tmp: Path) -> None:
    entry = {"auth": {"accessToken": SECRET, "expiresAt": int(time.time()) + 60}}
    check("soon means yes", credentials.needs_refresh(entry) is True)
    entry["auth"]["expiresAt"] = int(time.time()) + 7200
    check("far means no", credentials.needs_refresh(entry) is False)
    entry["auth"]["expiresAt"] = 0
    check("unknown expiry does not force a refresh", credentials.needs_refresh(entry) is False)


@with_state
def test_refresh_follows_the_bridge_contract(tmp: Path) -> None:
    write_bridge_account(tmp)
    credentials.seed()
    entry = credentials.load()[0]

    seen: dict[str, object] = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["method"] = request.get_method()
        return FakeResponse({"data": {"data": {"accessToken": "tok-new", "refreshToken": "ref-new",
                                              "expiresIn": 86400, "domain": "www.codebuddy.cn"}}})

    original = urllib.request.urlopen
    setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        check("refresh ok", credentials.refresh_and_save(entry) is True)
    finally:
        setattr(urllib.request, "urlopen", original)

    check("url is the plugin refresh path", str(seen["url"]).endswith("/v2/plugin/auth/token/refresh"), str(seen["url"]))
    check("method is POST", seen["method"] == "POST")
    headers = dict(seen["headers"] or {})
    check("sends refresh token header", headers.get("x-refresh-token") == REFRESH, str(list(headers)))
    check("sends client identity", headers.get("x-product-code") == "codebuddy")
    check("says it is a plugin refresh", headers.get("x-auth-refresh-source") == "plugin")
    stored = credentials.load()[0]["auth"]
    check("store got the new token", stored["accessToken"] == "tok-new")
    check("store got the new refresh token", stored["refreshToken"] == "ref-new")
    check("expiry recorded", stored["expiresAt"] > time.time() + 3600)


@with_state
def test_refresh_failure_keeps_the_old_token(tmp: Path) -> None:
    write_bridge_account(tmp)
    credentials.seed()
    entry = credentials.load()[0]

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))

    original = urllib.request.urlopen
    setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        ok = credentials.refresh_and_save(entry)
    finally:
        setattr(urllib.request, "urlopen", original)

    check("refresh reports failure", ok is False)
    check("old token kept", credentials.load()[0]["auth"]["accessToken"] == SECRET)
    check("error recorded", "401" in str(credentials.load()[0].get("last_error")), str(entry.get("last_error")))


@with_state
def test_refresh_without_a_refresh_token_is_refused(tmp: Path) -> None:
    write_bridge_account(tmp, refresh="")
    credentials.seed()
    entry = credentials.load()[0]
    check("refused", credentials.refresh(entry) is None)
    check("says why", "refreshToken" in str(entry.get("last_error")), str(entry.get("last_error")))


@with_state
def test_active_prefers_the_requested_region(tmp: Path) -> None:
    write_bridge_account(tmp, uid="cn1", uin="20001", backend="domestic")
    write_bridge_account(tmp, uid="gl1", uin="20002", backend="global")
    credentials.seed()
    cn = credentials.active("cn") or {}
    gl = credentials.active("global") or {}
    check("cn picked", cn.get("backend") == "domestic", str(cn.get("backend")))
    check("global picked", gl.get("backend") == "global", str(gl.get("backend")))


@with_state
def test_store_file_is_private(tmp: Path) -> None:
    write_bridge_account(tmp)
    credentials.seed()
    path = credentials.store_path()
    check("store exists", path.is_file())
    if os.name == "nt":
        import subprocess

        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True,
                             errors="replace").stdout
        check("no Everyone/Users grant", "Everyone" not in out and "BUILTIN\\Users" not in out, out[:200])


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
