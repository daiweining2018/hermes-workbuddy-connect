"""Randomizing a device identity must produce a valid, unpredictable, fresh pair.

`derive_device_id` is deterministic by design — the same uid and salt always give the same id, which
is what makes a stable fingerprint useful. It is also what makes it unhelpful once the platform
starts refusing that fingerprint: nothing about the derived value will change, so the only way out
is a new one.

`secrets.token_hex(18)` rather than `random`: this value goes on the wire as an identity, and a
predictable one would let another process reproduce it. 36 characters, matching `is_device_id` —
the same length the platform's own ids use.

Both ids are replaced together. Randomizing one and inheriting the other leaves half the old
fingerprint on the wire, which is the state this control exists to get out of.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import device  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def sandbox():
    """Pin the state directory: `state_dir()` is called per write, so a fresh dir each call
    would make every read see nothing."""
    fixed = Path(tempfile.mkdtemp(prefix="wb-device-"))
    device.state_dir = lambda: fixed
    return fixed


def test_the_new_ids_are_valid() -> None:
    sandbox()
    result = device.randomize_account("acct-1")
    row = (result.get("accounts") or {}).get("acct-1") or {}
    for key in ("machineId", "sessionId"):
        value = row.get(key) or ""
        check(f"{key} is 36 chars", len(value) == 36, f"len={len(value)}")
        check(f"{key} passes the format check", device.is_device_id(value), value)


def test_the_two_ids_differ() -> None:
    sandbox()
    result = device.randomize_account("acct-2")
    row = (result.get("accounts") or {}).get("acct-2") or {}
    check("machine != session", row.get("machineId") != row.get("sessionId"),
          f"{row.get('machineId')} / {row.get('sessionId')}")


def test_a_second_call_produces_new_ids() -> None:
    """The whole point: repeating must not return the same fingerprint."""
    sandbox()
    first = (device.randomize_account("acct-3").get("accounts") or {}).get("acct-3") or {}
    second = (device.randomize_account("acct-3").get("accounts") or {}).get("acct-3") or {}
    check("machineId changed", first.get("machineId") != second.get("machineId"),
          f"{first.get('machineId')} -> {second.get('machineId')}")
    check("sessionId changed", first.get("sessionId") != second.get("sessionId"),
          f"{first.get('sessionId')} -> {second.get('sessionId')}")


def test_two_accounts_get_different_ids() -> None:
    sandbox()
    one = (device.randomize_account("a").get("accounts") or {}).get("a") or {}
    two = (device.randomize_account("b").get("accounts") or {}).get("b") or {}
    check("not shared", one.get("machineId") != two.get("machineId"),
          f"{one.get('machineId')} / {two.get('machineId')}")


def test_a_missing_account_id_is_refused() -> None:
    sandbox()
    for value in ("", None, "   "):
        try:
            device.randomize_account(value)
        except ValueError:
            check(f"{value!r} refused", True)
        else:
            raise AssertionError(f"{value!r} was accepted")


def test_it_uses_a_cryptographic_source() -> None:
    """Guards the choice: `random` would be reproducible from a seed."""
    source = (ROOT / "device.py").read_text(encoding="utf-8")
    check("secrets is imported", "import secrets" in source, "secrets not imported")
    check("token_hex is used", "secrets.token_hex(18)" in source, "not minted cryptographically")
    check("random is not used for ids",
          "random.random" not in source and "random.randint" not in source,
          "a non-cryptographic source is in the module")


def test_the_route_and_the_button_exist() -> None:
    """Guards the wiring: a backend nobody can reach is not a feature."""
    api = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    check("the route accepts kind=randomize", '"randomize"' in api, "no route branch")
    check("it calls the device helper", "device_module.randomize_account" in api,
          "the branch does not call the helper")
    card = (ROOT / "desktop" / "ui" / "card.js").read_text(encoding="utf-8")
    check("the card posts it", "kind: 'randomize'" in card, "the card never posts it")
    check("a control renders", "onRandomize" in card, "no control")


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
