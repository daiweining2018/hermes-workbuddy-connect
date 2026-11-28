"""An export can be narrowed to the accounts the user actually wants to move.

Exporting everything is the right default — it is a backup. But a user moving ONE account should not
have to carry every other account's tokens through their clipboard to do it: these are **live**
tokens, so the narrower the export, the smaller the exposure.

Two decisions inside it:

* matching is against every identifier a caller might hold (uid, nickname, raw id), because an
  account picked by NAME in the UI must not be dropped for lacking its uid;
* an explicit empty list is refused by the route rather than treated as "all", because "none of
  them" and "all of them" are opposite requests.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import transfer  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


_ORIGINAL_ACCOUNTS_DIR = transfer.accounts_dir


try:  # pytest is optional here — the file must also run as `python tests/test_export_scope.py`
    import pytest

    @pytest.fixture(autouse=True)
    def _restore_accounts_dir():  # noqa: D103 - the point is the yield
        # `main()` restores, but pytest never calls `main()`: it collects the test
        # functions directly, so without this the last sandbox stays installed and
        # every later test in the session reads a dead temp directory.
        yield
        transfer.accounts_dir = _ORIGINAL_ACCOUNTS_DIR
except ImportError:  # pragma: no cover - only on a host without pytest
    pass


def sandbox() -> Path:
    directory = Path(tempfile.mkdtemp(prefix="wb-export-"))
    # `transfer.accounts_dir` is a module global: leaving the lambda installed
    # leaks this directory into every later test in the session, which is how an
    # unrelated round-trip export started reporting four accounts.
    transfer.accounts_dir = lambda: directory
    (directory / "account-a.json").write_text(json.dumps({
        "auth": {"accessToken": "token-A", "refreshToken": "refresh-A"},
        "account": {"uid": "u-A", "nickname": "Alpha"},
    }), encoding="utf-8")
    (directory / "account-b.json").write_text(json.dumps({
        "auth": {"accessToken": "token-B"},
        "account": {"uid": "u-B", "nickname": "Beta"},
    }), encoding="utf-8")
    return directory


def test_no_filter_exports_everything() -> None:
    sandbox()
    records = transfer.export_records()
    check("both accounts", len(records) == 2, str(len(records)))
    blob = json.dumps(records)
    check("both tokens present", "token-A" in blob and "token-B" in blob, blob[:80])


def test_a_filter_narrows_by_uid() -> None:
    sandbox()
    records = transfer.export_records(["u-A"])
    check("one account", len(records) == 1, str(len(records)))
    blob = json.dumps(records)
    check("only the asked token", "token-A" in blob, blob[:80])
    check("the other is excluded", "token-B" not in blob, blob[:80])


def test_a_filter_narrows_by_nickname() -> None:
    """An account picked by NAME in the UI must not be dropped for lacking its uid."""
    sandbox()
    records = transfer.export_records(["Beta"])
    check("matched by nickname", len(records) == 1, str(len(records)))
    check("it is the right one", "token-B" in json.dumps(records), json.dumps(records)[:80])


def test_a_filter_that_matches_nothing_exports_nothing() -> None:
    """Better an empty export than an unintended full one."""
    sandbox()
    check("empty", transfer.export_records(["nobody"]) == [],
          str(transfer.export_records(["nobody"])))


def test_the_text_form_is_scoped_too() -> None:
    sandbox()
    document = json.loads(transfer.export_text(["u-B"]))
    blob = json.dumps(document)
    check("one record", len(document) == 1, str(len(document)))
    check("the asked token is there", "token-B" in blob, blob[:80])
    check("the other is not", "token-A" not in blob, blob[:80])


def test_blank_filter_entries_are_ignored() -> None:
    sandbox()
    records = transfer.export_records(["  ", "", "u-A"])
    check("one match", len(records) == 1, str(len(records)))


def test_the_route_accepts_the_body() -> None:
    """Guards the wiring: a filter the route cannot pass changes nothing."""
    api = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    check("the route takes a body", "body: dict[str, Any] | None = None" in api,
          "no body parameter")
    check("it reads accountIds", "accountIds" in api, "the route does not read the filter")
    check("it passes the scope through", "transfer.export_text, selected" in api,
          "the scope is not passed")
    check("it reports whether it was scoped", '"scoped": selected is not None' in api,
          "the caller cannot tell a scoped export from a full one")


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    try:
        for test in tests:
            test()
            print(f"  ok  {test.__name__}")
    finally:
        # Always hand the real resolver back, even when a test fails mid-way.
        transfer.accounts_dir = _ORIGINAL_ACCOUNTS_DIR
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
