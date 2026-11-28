"""自己的登录：三步契约、一个截止时间、没有 uid 不算成功。

锚点是桥接源码里的 `begin_login` / `complete_login`（`codebuddy_client_demo.py`）。
这里全部用假的 HTTP 层，不发起真实授权。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import credentials  # noqa: E402
import login  # noqa: E402


PASSED: list[str] = []
TOKEN = "tok-access-do-not-print"
STATE = "state-abc"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class Script:
    """按顺序吐出预设应答，并记录每次调用的 URL 与头。"""

    def __init__(self, answers: list[tuple[int, Any]]):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, method, url, headers, timeout=20.0, body=None):
        self.calls.append((method, url, dict(headers)))
        if not self.answers:
            return 200, {}
        status, payload = self.answers.pop(0)
        if isinstance(payload, (dict, list)):
            return status, payload
        return status, str(payload)

    def __enter__(self):
        self._original = login._call
        login._call = self  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc):
        login._call = self._original  # type: ignore[assignment]
        return False


def test_each_region_signs_in_on_its_own_host() -> None:
    """The QR code and link must point at the region the user picked.

    The 国际版 tab drew a `copilot.tencent.com` QR — the CN site — because
    `ENDPOINTS["global"]` said `https://www.codebuddy.ai`, a different product on
    a different domain. Nothing failed loudly: codebuddy.ai answers
    `/v2/plugin/auth/state` with 200 and hands back an authUrl, so the panel
    happily encoded a QR for the wrong site. Measured 2026-11-27, all four hosts
    issue a state, which is exactly why the base has to be asserted rather than
    inferred from "the call succeeded".

    Upstream's own rule (dsh `src/oauth.ts`): CN signs in on `www.codebuddy.cn`,
    the international desktop app on `www.workbuddy.ai`, and a token minted at
    one international host is refused by the other.
    """
    import login

    check("cn signs in on the billing host",
          login._endpoint("domestic") == "https://www.codebuddy.cn",
          login._endpoint("domestic"))
    check("global signs in on workbuddy.ai",
          login._endpoint("global") == "https://www.workbuddy.ai",
          login._endpoint("global"))
    # The two must never collide, and neither may be the other product's domain.
    check("the regions do not share a host",
          login._endpoint("domestic") != login._endpoint("global"))
    check("the international base is not codebuddy.ai",
          "codebuddy.ai" not in login._endpoint("global"),
          login._endpoint("global"))
    # An unknown region must not silently fall through to the international
    # gateway: a CN credential polled against workbuddy.ai is refused.
    check("an unknown region is treated as cn",
          login._endpoint("nonsense") == login._endpoint("domestic"))


def test_begin_asks_the_chosen_region() -> None:
    """`begin('global')` must hit the global host, not the CN one."""
    with Script([(200, {"data": {"data": {
            "authUrl": "https://www.workbuddy.ai/login?platform=workbuddy&state=x",
            "state": STATE}}})]) as script:
        result = login.begin("global")
    method, url, headers = script.calls[0]
    check("global begin posts to workbuddy.ai",
          url.startswith("https://www.workbuddy.ai/v2/plugin/auth/state"), url)
    check("global begin sends the matching domain",
          headers.get("X-Domain") == "www.workbuddy.ai", str(headers))
    check("the auth url is the global sign-in page",
          result["auth_url"] == "https://www.workbuddy.ai/login?platform=workbuddy&state=x",
          result["auth_url"])


def test_the_two_channels_both_use_the_url_the_service_issued() -> None:
    """Neither channel rewrites the URL, because the service binds `state` to a platform.

    This test used to assert the opposite for global: that the bare
    `/login?platform=workbuddy&state=…` reply must be rewritten into
    `/login/?platform=website&state=…&redirect_uri=…&product=workbuddy`. The reasoning was
    that the SPA needs a `redirect_uri` to land on. The pages do serve byte-identical HTML
    (23207 B), so the mistake was invisible from the page — but the sign-in it performed
    belonged to `platform=website`, while `/v2/plugin/auth/token` only releases tokens for
    the `platform=workbuddy` state it issued. Users finished signing in and the poll kept
    answering `11217 login ing...` until the deadline.

    Upstream (`src/oauth.ts`) never rewrites: it takes `authUrl` and that is the end of it.
    """
    import login

    issued_cn = f"https://www.codebuddy.cn/login?platform=workbuddy&state={STATE}"
    issued_gl = f"https://www.workbuddy.ai/login?platform=workbuddy&state={STATE}"

    check("cn uses the service url verbatim",
          login._sign_in_url("https://www.codebuddy.cn", STATE, backend="domestic",
                             upstream_auth_url=issued_cn) == issued_cn)
    check("global uses the service url verbatim",
          login._sign_in_url("https://www.workbuddy.ai", STATE, backend="global",
                             upstream_auth_url=issued_gl) == issued_gl)
    check("global does not claim a website platform",
          "platform=website" not in login._sign_in_url(
              "https://www.workbuddy.ai", STATE, backend="global",
              upstream_auth_url=issued_gl))


def test_begin_returns_the_url_the_service_issued() -> None:
    """`begin` must report the service's URL unchanged, and the state it polls."""
    issued = f"https://www.workbuddy.ai/login?platform=workbuddy&state={STATE}"
    with Script([(200, {"data": {"data": {
            "authUrl": issued, "state": STATE}}})]) as script:
        result = login.begin("global")
    check("state is what upstream issued", result["state"] == STATE, result["state"])
    check("the url is upstream's own", result["auth_url"] == issued, result["auth_url"])
    check("no rewrite happened", result["auth_url"] == result["upstream_auth_url"],
          f'{result["auth_url"]} != {result["upstream_auth_url"]}')


def test_begin_reads_auth_url_and_state() -> None:
    with Script([(200, {"data": {"data": {"authUrl": f"https://www.codebuddy.cn/login?platform=workbuddy&state={STATE}", "state": STATE}}})]) as script:
        result = login.begin("domestic")
    check("begin ok", result.get("ok") is True, str(result))
    # The URL is passed through, so guard the one thing passing through could get wrong:
    # a reply that names a DIFFERENT host must not redirect the user off-channel. The state
    # belongs to the host we asked, so anything else is not a sign-in we can complete.
    host = urllib.parse.urlsplit(result["auth_url"]).netloc
    check("the url stays on the host we asked", host == "www.codebuddy.cn", host)
    check("auth url is the cn sign-in page",
          result["auth_url"] == f"https://www.codebuddy.cn/login?platform=workbuddy&state={STATE}",
          result["auth_url"])
    check("state kept", result["state"] == STATE)
    method, url, headers = script.calls[0]
    check("posts to auth/state", method == "POST" and "/v2/plugin/auth/state" in url, url)
    # The upstream plugin declares `platform=workbuddy` here. We used to send
    # `VSCode` (copied from the legacy bridge), which described a different client
    # than the one making the call — every request already carries the WorkBuddy
    # User-Agent and `X-Product`. Asserted through the constant so the next rename
    # cannot silently drift from the URL.
    check("names the platform", f"platform={login.PLATFORM}" in url, url)
    check("platform is workbuddy", login.PLATFORM == "workbuddy", login.PLATFORM)
    check("says no auth needed", headers.get("X-No-Authorization") == "true", str(headers))
    check("sends the domain", bool(headers.get("X-Domain")), str(headers))


def test_begin_rejects_a_payload_without_state() -> None:
    with Script([(200, {"data": {"data": {"authUrl": "https://x/y"}}})]):
        result = login.begin("domestic")
    check("refused", result.get("ok") is False and "authUrl" in str(result.get("error")), str(result))


def test_begin_reports_http_failure() -> None:
    with Script([(500, "boom")]):
        result = login.begin("domestic")
    check("http failure named", result.get("ok") is False and "500" in str(result.get("error")), str(result))


def test_wait_polls_token_then_account() -> None:
    answers = [
        (200, {}),                                                            # 还没授权
        (200, {"data": {"data": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400}}}),
        (200, {"data": {"data": {"uid": "u1", "uin": "10001", "nickname": "甲"}}}),
    ]
    with Script(answers) as script:
        result = login.wait(STATE, "domestic", timeout=30, interval=0, sleep=lambda _s: None)
    check("wait ok", result.get("ok") is True, str(result))
    check("token captured", result["auth"]["accessToken"] == TOKEN)
    check("account captured", result["account"]["uid"] == "u1")
    urls = [url for _m, url, _h in script.calls]
    check("token polled before account", "/auth/token" in urls[0] and "/account" in urls[-1], str(urls))
    # `/account` before `/login/account`: the legacy path answers 12151 with an
    # empty data envelope for every credential, so it can only be a fallback.
    check("the modern profile path is tried first",
          urls[-1].endswith("/v2/plugin/account"), str(urls[-1]))
    check("account poll carries the bearer", any(h.get("Authorization") == f"Bearer {TOKEN}" for _m, _u, h in script.calls))


def test_wait_times_out_without_authorisation() -> None:
    with Script([(200, {})] * 3):
        result = login.wait(STATE, "domestic", timeout=0.01, interval=0, sleep=lambda _s: None)
    check("timeout reported", result.get("ok") is False and "超时" in str(result.get("error")), str(result))


def test_wait_refuses_an_account_without_uid() -> None:
    answers = [
        (200, {"data": {"data": {"accessToken": TOKEN}}}),
        (200, {"data": {"data": {"nickname": "甲"}}}),  # 没有 uid
    ]
    with Script(answers * 3):
        result = login.wait(STATE, "domestic", timeout=0.05, interval=0, sleep=lambda _s: None)
    check("refused", result.get("ok") is False and "uid" in str(result.get("error")), str(result))


def test_save_merges_into_the_same_store() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            first = login.save("domestic",
                               {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400, "domain": "d"},
                               {"uid": "u1", "uin": "10001", "nickname": "甲"})
            check("first save ok", first.get("ok") is True, str(first))
            check("becomes active", (credentials.load()[0] or {}).get("active") is True)
            second = login.save("domestic",
                                {"accessToken": TOKEN + "2", "refreshToken": "r2", "expiresIn": 86400},
                                {"uid": "u1", "uin": "10001", "nickname": "甲"})
            check("same account overwrites", second.get("count") == 1, str(second))
            check("token updated", credentials.load()[0]["auth"]["accessToken"] == TOKEN + "2")
            check("expiry recorded", credentials.load()[0]["auth"]["expiresAt"] > 0)
            check("machine id shaped like the official one", len(credentials.load()[0]["machineId"]) == 36)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_save_refuses_a_tokenless_entry() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            result = login.save("domestic", {}, {"uid": "u1"})
            check("refused", result.get("ok") is False, str(result))
            check("nothing written", credentials.load() == [])
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_login_wires_the_three_steps() -> None:
    answers = [
        (200, {"data": {"data": {"authUrl": f"https://www.codebuddy.cn/login?platform=workbuddy&state={STATE}", "state": STATE}}}),
        (200, {"data": {"data": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400}}}),
        (200, {"data": {"data": {"uid": "u9", "uin": "10009", "nickname": "乙"}}}),
    ]
    seen: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            with Script(answers):
                result = login.login("domestic", timeout=10, on_url=seen.append, interval=0)
            check("login ok", result.get("ok") is True, str(result))
            check("url surfaced", bool(seen) and seen[0].startswith("https://www.codebuddy.cn/login"), str(seen))
            check("saved account", result.get("id") == "10009", str(result.get("id")))
            check("in the store", any(item["id"] == "10009" for item in credentials.load()))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
