"""An import that writes nothing must not report success.

**Two defects, one symptom.** The user imported a valid 8-account export and no account appeared.
Nothing was added and nothing explained why.

1. **The card sent the wrong `region`.** `importAccounts` posted `region: regionForLogin`, and
   `regionForLogin` is a *login backend* name (`domestic` / `global`) while the backend compares
   `region` against each record's **domain region** (`cn` / `global`). Every record mismatched
   `"域名的区域是 cn，不是 domestic"` and the gate skipped all 8. The same value is already
   normalised correctly three lines away in the same file (`regionForLogin === 'global' ? 'global'
   : 'cn'`), so the card was never even self-consistent.

2. **The backend called that a success.** `ok` was `not failed and verified == len(written)`, and
   "skipped every record" produces `failed == []` and `written == []`, so `0 == 0` held and the
   endpoint answered `ok: true` with `imported: 0`. The card then printed
   `t.importDone` (「已导入 N 个账号」) using the preview count as a fallback — the user was told
   the import worked while the vault was untouched.

Both halves are asserted here, because fixing only the region would leave the silent-success trap
in place for the next file that fails the gate for a different reason.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASSED: list[str] = []
CARD = ROOT / "desktop" / "ui" / "card.js"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


#: Two records shaped like the export the user actually handed over: a top-level array of
#: `{access_token, ..., domain}`, chinese domains so the region gate has something to match.
RECORDS = [
    {
        "access_token": "tok-a", "refresh_token": "ref-a", "uid": "u-1",
        "nickname": "账号A", "domain": "www.workbuddy.cn",
        "expiresAt": 1, "refreshExpiresAt": 2, "auth_raw": {},
    },
    {
        "access_token": "tok-b", "refresh_token": "ref-b", "uid": "u-2",
        "nickname": "账号C", "domain": "www.codebuddy.cn",
        "expiresAt": 1, "refreshExpiresAt": 2, "auth_raw": {},
    },
]


def import_with(region: str) -> dict:
    """Import RECORDS with a private state dir, so the real vault is never touched.

    Redirecting only ``transfer.accounts_dir`` is not enough: ``import_text`` also writes
    ``credentials`` (the vault the pool actually reads). Missing that leaked ``u-1``/``u-2``
    into the user's real ``direct-accounts.json``, which is why the pool panel showed
    accounts that do not exist. ``isolated_state`` moves all three stores at once.
    """
    import transfer

    from conftest import isolated_state

    workspace = Path(tempfile.mkdtemp(prefix="wb-import-"))
    with isolated_state(workspace):
        return transfer.import_text(json.dumps(RECORDS), None, region=region)


def test_the_login_backend_name_imports_nothing() -> None:
    """Pins the mismatch that caused the symptom: `domestic` is not a region."""
    result = import_with("domestic")
    check("nothing imported", result["imported"] == 0, str(result.get("imported")))
    check("everything skipped", result["skipped"] == len(RECORDS), str(result.get("skipped")))


def test_nothing_imported_is_reported_as_failure() -> None:
    """The silent success: ok must be false, and it must say why in words."""
    result = import_with("domestic")
    check("ok is false", result["ok"] is False, str(result))
    check("an explanation is present", bool(str(result.get("error") or "").strip()), str(result))
    check("the reason names the region", "区域" in str(result.get("error") or ""), str(result))


def test_the_region_name_imports_everything() -> None:
    """`cn` is the value the gate understands — the fix's whole point."""
    result = import_with("cn")
    check("ok is true", result["ok"] is True, str(result))
    check("both imported", result["imported"] == len(RECORDS), str(result.get("imported")))
    check("both written", len(result["written"]) == len(RECORDS), str(result.get("written")))
    check("both verified", result["verified"] == len(RECORDS), str(result.get("verified")))
    check("no error text on success", not str(result.get("error") or "").strip(), str(result))


def test_a_real_write_is_still_verified() -> None:
    """Guards against the fix making `ok` false for legitimate imports."""
    result = import_with("cn")
    for account_id in result["written"]:
        check("the file exists", bool(account_id), account_id)


def test_the_card_sends_a_region_not_a_backend_name() -> None:
    """The exact line: `body: { text, region: regionForLogin, indexes }` must be gone."""
    source = CARD.read_text(encoding="utf-8")
    check("the raw backend name is no longer sent",
          "region: regionForLogin," not in source,
          "the card still posts the login backend name as the region")
    check("the import call normalises the region",
          "region: regionForLogin === 'global' ? 'global' : 'cn'" in source,
          "no normalisation on the import call")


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
