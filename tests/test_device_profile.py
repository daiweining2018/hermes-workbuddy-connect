"""Per-account device profile: the tier choice and the id overrides.

Upstream's `device-profile` route. Two decisions ported deliberately:

* **No draft.** Both writes take effect immediately. A device identity that needs a
  Save button makes "what did I actually send?" a guess, which defeats the control.
* **Mode and account are separate `kind`s.** One answers "which tier does this
  machine use", the other "what does this one account claim".

The overrides matter because derived ids are a function of (uid, salt): two accounts
already differ, but a user who needs a specific machineId — a test rig, a report
someone else must reproduce — has no way to say so without this.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import device  # noqa: E402


PASSED: list[str] = []
MACHINE = "a" * 36
SESSION = "b" * 36


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class sandbox:
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._original = device.state_dir
        device.state_dir = lambda: Path(self._tmp.name)
        return Path(self._tmp.name)

    def __exit__(self, *exc):
        device.state_dir = self._original
        self._tmp.cleanup()
        return False


def test_default_document_reports_config_as_the_source() -> None:
    with sandbox():
        doc = device.profile_document()
        check("ok", doc.get("ok") is True, str(doc))
        check("mode falls back to auto", doc.get("mode") == "auto", str(doc))
        check("source is config", doc.get("modeSource") == "config", str(doc))
        check("both tiers offered", doc.get("availableTiers") == ["virtual", "real"], str(doc))


def test_mode_switch_persists_and_rejects_junk() -> None:
    with sandbox():
        device.set_mode("virtual")
        check("mode stored", device.read_profile()["mode"] == "virtual", str(device.read_profile()))
        check("source is stored", device.profile_document()["modeSource"] == "stored")

        device.set_mode("")
        check("empty clears back to config", device.profile_document()["mode"] == "auto")

        for bad in ("mars", "REAL-ish", "1"):
            try:
                device.set_mode(bad)
            except ValueError:
                continue
            raise AssertionError(f"accepted mode {bad!r}")


def test_account_override_replaces_the_derived_pair() -> None:
    with sandbox():
        credential = {"id": "acct1", "uid": "uid-abc"}
        config = {"device": {"enabled": True}}

        derived = device.identity_for(credential, config=config)
        base_machine = (derived.get("headers") or {}).get("X-Machine-ID")
        check("a virtual identity is derived", bool(base_machine), str(derived.get("detail")))
        check("no override yet", (derived.get("detail") or {}).get("override") is False)

        device.set_account("acct1", machine_id=MACHINE, session_id=SESSION)
        overridden = device.identity_for(credential, config=config)
        check("machine override wins",
              (overridden.get("headers") or {}).get("X-Machine-ID") == MACHINE,
              str(overridden.get("headers")))
        check("session override wins",
              (overridden.get("headers") or {}).get("X-Session-ID") == SESSION,
              str(overridden.get("headers")))
        check("override is reported", (overridden.get("detail") or {}).get("override") is True)

        # A different account is unaffected by acct1's override.
        other = device.identity_for({"id": "acct2", "uid": "uid-xyz"}, config=config)
        check("overrides are per account",
              (other.get("headers") or {}).get("X-Machine-ID") != MACHINE,
              str(other.get("headers")))


def test_an_empty_override_clears_that_field() -> None:
    with sandbox():
        device.set_account("acct1", machine_id=MACHINE, session_id=SESSION)
        device.set_account("acct1", machine_id="")
        stored = device.read_profile()["accounts"]["acct1"]
        check("machine cleared", "machineId" not in stored, str(stored))
        check("session kept", stored.get("sessionId") == SESSION, str(stored))
        device.set_account("acct1", session_id="")
        check("account entry removed when empty",
              "acct1" not in device.read_profile()["accounts"],
              str(device.read_profile()))


def test_a_malformed_id_is_refused_not_stored() -> None:
    with sandbox():
        for bad in ("not-hex", "A" * 36, "a" * 35, ""):
            if bad == "":
                continue
            try:
                device.set_account("acct1", machine_id=bad)
            except ValueError:
                continue
            raise AssertionError(f"accepted machine id {bad!r}")
        # A stored value that is not a device id is dropped on read, so a hand-edited
        # file cannot make every request carry a malformed header.
        path = device.profile_path()
        path.write_text(json.dumps({"version": 1, "mode": "virtual",
                                    "accounts": {"acct1": {"machineId": "junk"}}}),
                        encoding="utf-8")
        check("junk dropped on read", device.read_profile()["accounts"] == {},
              str(device.read_profile()))


def test_real_mode_without_a_token_sends_nothing_rather_than_deriving() -> None:
    with sandbox():
        device.set_mode("real")
        identity = device.identity_for({"id": "a", "uid": "u"},
                                      config={"device": {"enabled": True}})
        check("no headers", not (identity.get("headers") or {}), str(identity))
        check("explains itself", "真实档" in str((identity.get("detail") or {}).get("reason", "")
                                                + str((identity.get("detail") or {}).get("note", ""))),
              str(identity.get("detail")))


def test_routes_validate_kind_and_mode() -> None:
    import asyncio

    import plugin_api

    with sandbox():
        doc = asyncio.run(plugin_api.device_profile())
        check("GET ok", doc.get("ok") is True, str(doc))

        for bad in ({"kind": "junk"}, {"kind": "mode", "mode": "mars"},
                    {"kind": "account"}, {"kind": "account", "accountId": "a", "machineId": "junk"}):
            try:
                asyncio.run(plugin_api.device_profile_write(bad))
            except plugin_api.HTTPException as exc:
                check(f"rejects {bad}", exc.status_code == 400, str(exc.detail))
            else:
                raise AssertionError(f"accepted {bad}")

        ok = asyncio.run(plugin_api.device_profile_write({"kind": "mode", "mode": "virtual"}))
        check("a valid write succeeds", ok.get("ok") is True and ok.get("mode") == "virtual", str(ok))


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
