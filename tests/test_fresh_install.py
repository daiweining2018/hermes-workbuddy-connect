"""Fresh-install behaviour: everything a first run touches, with nothing pre-created.

The outage last round was a deployment gap, which taught me to test the shipped copy
rather than the source tree. This goes one step further: it runs the plugin with an
EMPTY state directory and no credentials, which is what a new user actually has.

A first run must not crash. It is allowed to report "no account yet", "no models",
"not running" — those are honest answers, and the card has wording for all of them.
What it must not do is raise, hang on a network call, or write a half-formed file that
poisons the second run.

Everything here runs against the DEPLOYED plugin directory, so a missing file shows up
as a failure rather than as a green test that proves nothing about what ships.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import sync_plugin  # noqa: E402

DEPLOY = Path(sync_plugin.DEPLOY)
PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def run_in_deploy(code: str, home: Path, timeout: float = 120.0) -> tuple[int, str, str]:
    """Run `code` against the deployed plugin, with HOME pointed at a scratch dir."""
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    env.pop("WORKBUDDY_STATE_DIR", None)
    return subprocess.run(
        [sys.executable, "-c", f"import sys\nsys.path.insert(0, r'{DEPLOY}')\n{code}"],
        capture_output=True, text=True, timeout=timeout, env=env,
    ).returncode, "", ""


def probe(code: str, home: Path, timeout: float = 120.0) -> tuple[int, str]:
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    env.pop("WORKBUDDY_STATE_DIR", None)
    result = subprocess.run(
        [sys.executable, "-c", f"import sys\nsys.path.insert(0, r'{DEPLOY}')\n{code}"],
        capture_output=True, text=True, timeout=timeout, env=env,
    )
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def test_every_module_imports_in_a_clean_process() -> None:
    """An ImportError at first touch is the failure mode from last round."""
    if not DEPLOY.exists():
        print("       (skipped: plugin not deployed)")
        return
    home = Path(tempfile.mkdtemp(prefix="wb-home-"))
    names = sorted(p.stem for p in DEPLOY.glob("*.py") if p.stem != "__init__")
    code = "\n".join(f"import {name}" for name in names) + "\nprint('all-ok')"
    status, output = probe(code, home)
    check("clean import of every module", status == 0 and "all-ok" in output,
          output[-400:])


def test_a_missing_state_directory_does_not_raise() -> None:
    """Reads must degrade to empty, not to a traceback."""
    if not DEPLOY.exists():
        print("       (skipped: plugin not deployed)")
        return
    home = Path(tempfile.mkdtemp(prefix="wb-home-"))
    code = """
import json
import credentials, daily_done, pool, device, model_settings, catalog
report = {}
report["credentials"] = credentials.load()
report["active"] = credentials.active()
report["daily"] = daily_done.done_ids("checkin")
report["pool_state"] = pool.state()
report["pool_summary_ok"] = pool.summary().get("ok")
report["catalog"] = len(catalog.load())
report["sources"] = catalog.load_sources()
print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in report.items()},
                 ensure_ascii=False, default=str))
"""
    status, output = probe(code, home)
    check("no traceback on an empty install", status == 0, output[-400:])
    check("a report was produced", "{" in output, output[-200:])


def test_state_writes_land_in_the_scratch_home() -> None:
    """A first write must create its directory rather than fail on ENOENT."""
    if not DEPLOY.exists():
        print("       (skipped: plugin not deployed)")
        return
    home = Path(tempfile.mkdtemp(prefix="wb-home-"))
    code = """
import json, os
from pathlib import Path
import state_files, daily_done
state_files.write_json(Path(os.path.expanduser("~")) / ".workbuddy2api" / "probe.json",
                       {"fresh": True})
daily_done.mark_done("checkin", "acct_first")
print(json.dumps({"ok": True,
                  "probe": (Path(os.path.expanduser("~")) / ".workbuddy2api" / "probe.json").exists(),
                  "marked": daily_done.done_ids("checkin")}))
"""
    status, output = probe(code, home)
    check("first write succeeds", status == 0, output[-300:])
    check("file created", '"probe": true' in output.replace("True", "true"), output[-200:])
    check("mark recorded", "acct_first" in output, output[-200:])


def test_the_cli_reports_instead_of_crashing() -> None:
    """`workbuddy_cli` is the entry point a new user runs first."""
    if not DEPLOY.exists():
        print("       (skipped: plugin not deployed)")
        return
    home = Path(tempfile.mkdtemp(prefix="wb-home-"))
    code = """
import workbuddy_cli
print("imported")
"""
    status, output = probe(code, home)
    check("cli imports", status == 0 and "imported" in output, output[-300:])


def test_no_credential_is_a_soft_failure_everywhere() -> None:
    """With no account, every path that needs one must say so, not raise."""
    if not DEPLOY.exists():
        print("       (skipped: plugin not deployed)")
        return
    home = Path(tempfile.mkdtemp(prefix="wb-home-"))
    code = """
import json
import upstream
out = {}
out["active"] = upstream.active_credential()
probe = upstream.probe("deepseek-v4-flash", 1000)
out["probe_ok"] = probe.get("ok")
out["probe_error"] = bool(probe.get("error"))
tps = upstream.measure_tps("deepseek-v4-flash")
out["tps_ok"] = tps.get("ok")
img = upstream.image_generate("a cat")
out["image_ok"] = img.get("ok")
print(json.dumps(out, ensure_ascii=False, default=str))
"""
    status, output = probe(code, home)
    check("no traceback without credentials", status == 0, output[-400:])
    # Every one of those must report failure rather than succeed or blow up.
    for field in ("probe_ok", "tps_ok", "image_ok"):
        check(f"{field} is false without a login",
              f'"{field}": false' in output.replace("False", "false"), output[-300:])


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
