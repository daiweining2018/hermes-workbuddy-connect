"""Sign-in protocol details that upstream fixed and we had drifted from.

Three corrections, each with a concrete failure it prevents:

* **`platform`** — every request already carries the WorkBuddy client's own
  User-Agent and `X-Product`, so declaring `platform=VSCode` in the sign-in URL
  described a different client than the one making the call.
* **the profile path** — `/login/account` answers `12151 not choose login account`
  with an empty `data` for EVERY credential. Accepting that empty profile made every
  OAuth account hash to the same vault id and display as 未命名账号
  (upstream #267/#268/#269). So `/account` is tried first and a response is only
  accepted when it names a uid.
* **the token fallback** — when neither profile endpoint names anybody, the token's
  own claims still do. Refusing the login over a missing display name would throw
  away a credential that `/auth/token` already accepted.

The JWT read is explicitly NOT authentication: the bytes are attacker-controlled.
Only non-empty strings are used, and only as display metadata plus an id seed.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import login  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def make_token(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{payload}.sig"


def test_platform_names_the_client_that_is_calling() -> None:
    check("platform is workbuddy", login.PLATFORM == "workbuddy", login.PLATFORM)
    # The sign-in URL must use it, not a literal.
    source = (ROOT / "login.py").read_text(encoding="utf-8")
    check("URL uses the constant", "platform={urllib.parse.quote(PLATFORM)}" in source)


def test_the_profile_path_is_tried_before_the_legacy_one() -> None:
    check("two paths", len(login.ACCOUNT_PATHS) == 2, str(login.ACCOUNT_PATHS))
    check("/account first", login.ACCOUNT_PATHS[0] == "/v2/plugin/account", login.ACCOUNT_PATHS[0])
    check("legacy kept as fallback",
          login.ACCOUNT_PATHS[1] == "/v2/plugin/login/account", login.ACCOUNT_PATHS[1])


def test_a_profile_without_a_uid_is_not_an_identity() -> None:
    for empty in ({}, {"uid": ""}, {"uid": "   "}, {"nickname": "x"}, None, []):
        check(f"refuses {empty!r}", login._profile_has_identity(empty) is False, str(empty))
    for real in ({"uid": "123"}, {"Uid": 456}, {"userId": "abc"}, {"UserID": 7}):
        check(f"accepts {real!r}", login._profile_has_identity(real) is True, str(real))


def test_token_claims_recover_identity_when_the_profile_is_empty() -> None:
    token = make_token({"uin": "100000000001", "nickname": "tester", "sub": "s1"})
    claims = login.jwt_identity_of(token)
    check("uin read", claims["uin"] == "100000000001", str(claims))
    check("nickname read", claims["nickname"] == "tester", str(claims))

    identity = login._identity_from_token(token)
    check("identity built", isinstance(identity, dict), str(identity))
    check("uid seeded from uin", identity["uid"] == "100000000001", str(identity))
    check("marked as inferred", identity["identity_source"] == "jwt", str(identity))


def test_two_different_tokens_do_not_collide() -> None:
    """The duplicate-id bug: every empty profile hashed to one vault id."""
    a = login._identity_from_token(make_token({"uin": "111"}))
    b = login._identity_from_token(make_token({"uin": "222"}))
    check("different ids", a["uid"] != b["uid"], f"{a['uid']} vs {b['uid']}")


def test_a_token_naming_nobody_yields_nothing() -> None:
    for token in ("", "garbage", "a.b", make_token({}), make_token({"nickname": "x"})):
        check(f"no identity from {token[:12]!r}", login._identity_from_token(token) is None, token[:24])


def test_a_malformed_token_does_not_raise() -> None:
    for token in ("a.!!!.c", "a." + "x" * 5 + ".c", "onlyonepart"):
        try:
            claims = login.jwt_identity_of(token)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"raised {exc} for {token!r}") from exc
        check(f"empty claims for {token[:10]!r}", claims == {"sub": "", "nickname": "",
                                                            "uin": "", "preferred_username": ""},
              str(claims))


def test_the_sign_in_url_is_reachable() -> None:
    """A live check: the upstream must still issue a state and an auth URL."""
    result = login.begin("domestic")
    check("begin ok", result.get("ok") is True, str(result.get("error")))
    check("auth url present", bool(result.get("auth_url")), str(result)[:120])
    check("state present", bool(result.get("state")), str(result)[:120])
    check("url is https", str(result.get("auth_url", "")).startswith("https://"),
          str(result.get("auth_url"))[:40])


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
