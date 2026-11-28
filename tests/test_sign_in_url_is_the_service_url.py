"""The browser is sent to the URL the sign-in service issued, never a rewritten one.

Upstream (`src/oauth.ts:oauthStart`) reads `authUrl` / `auth_url` / `url` / `Url` from the
`/v2/plugin/auth/state` reply and only synthesises `/login?state=…` when the reply carried
none. Rewriting that URL is not a cosmetic difference: the service binds the browser
session to the `state` it issued *for a particular platform*, so a link that changes
`platform` produces a sign-in the token endpoint will not honour.

That is exactly what shipped for the global channel — `/login/?platform=website&state=…&
redirect_uri=…&product=workbuddy` — and the symptom was a user who completed the sign-in
in the browser while the poll kept answering `11217 login ing...` until the deadline. The
old justification was that both URLs serve byte-identical HTML, which is true, and which
is why the bug survived: rendering the same page is not performing the same flow.
"""
from __future__ import annotations

import login


ISSUED = "https://www.workbuddy.ai/login?platform=workbuddy&state=STATE-1"


def test_a_global_url_from_the_service_is_used_verbatim():
    assert login._sign_in_url("https://www.workbuddy.ai", "STATE-1",
                              backend="global", upstream_auth_url=ISSUED) == ISSUED


def test_a_domestic_url_from_the_service_is_used_verbatim():
    issued = "https://www.codebuddy.cn/login?platform=workbuddy&state=STATE-1"
    assert login._sign_in_url("https://www.codebuddy.cn", "STATE-1",
                              backend="domestic", upstream_auth_url=issued) == issued


def test_the_platform_parameter_is_never_rewritten():
    """The regression that broke 国际版: `platform=workbuddy` became `platform=website`.

    Asserted on the parameter rather than the whole string so a harmless future
    addition to the URL does not fail this test — only a change of platform does.
    """
    url = login._sign_in_url("https://www.workbuddy.ai", "STATE-1",
                             backend="global", upstream_auth_url=ISSUED)
    assert "platform=workbuddy" in url
    assert "platform=website" not in url
    assert "redirect_uri" not in url


def test_no_url_from_the_service_falls_back_to_the_platform_shape():
    """When the reply carries no URL, CN still needs `platform`, global does not claim one.

    CN's host documents `/login?platform=workbuddy&state=…` as its entry point. For
    global we synthesise only the state, matching upstream's own fallback
    (`${base}/login?state=…`) — inventing `platform=website` here is what broke it.
    """
    cn = login._sign_in_url("https://www.codebuddy.cn", "S", backend="domestic")
    assert cn == "https://www.codebuddy.cn/login?platform=workbuddy&state=S"

    glob = login._sign_in_url("https://www.workbuddy.ai", "S", backend="global")
    assert glob == "https://www.workbuddy.ai/login?state=S"


def test_begin_returns_the_service_url_unchanged(monkeypatch):
    """`begin` must not transform what the service handed back."""
    monkeypatch.setattr(login, "_call", lambda *a, **k: (
        200, {"code": 0, "data": {"authUrl": ISSUED, "state": "STATE-1"}}
    ))
    result = login.begin("global")
    assert result["ok"] is True
    assert result["auth_url"] == ISSUED
    assert result["upstream_auth_url"] == ISSUED


def test_begin_accepts_the_alternate_url_spellings(monkeypatch):
    """`url` and `Url` are accepted too — upstream's `firstString` list."""
    for key in ("url", "Url"):
        monkeypatch.setattr(login, "_call", lambda *a, _k=key, **kw: (
            200, {"code": 0, "data": {_k: ISSUED, "state": "STATE-1"}}
        ))
        assert login.begin("global")["auth_url"] == ISSUED
