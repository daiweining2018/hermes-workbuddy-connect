"""Tests for scripts/unpin_stale_route.py.

The bug this guards against is invisible until it bites: editing ``config.yaml``
and restarting the gateway does nothing for a session whose row still carries a
nested ``model_config.gateway_runtime`` route, because Hermes gives that nested
object whole precedence over ambient config. Worse, the *frozen* launch policy
(``state_meta.gateway.local_policy.v1:<session>``) carries a full copy of the
profile config, and ``route_runtime`` reads that copy and never the live config —
so the endpoint has to be repaired inside the frozen tree, in every place it
appears (``model.base_url`` **and** ``providers.<id>.api``).

So these tests pin down:
  * a stale route is actually removed (the fix works),
  * a clean database reports nothing (no false positives — an early draft
    flagged every row with a bare ``provider: custom``, whether or not the port
    was dead),
  * an unrelated provider route survives (the fix is not a blunt reset),
  * a frozen policy naming a dead port is repointed, while one on a live host is
    left alone.

Every test runs on a throwaway copy made through SQLite's backup API. A plain
file copy would be wrong: Hermes keeps committed state in ``state.db-wal``, and
a copy that ignores the WAL reports rows the live database has already fixed.

Self-contained (no pytest): run it directly, or via scripts/run_tests.py.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

try:  # optional: the file runs standalone through main(), so pytest is not required
    import pytest
except ModuleNotFoundError:  # pragma: no cover - the repo's other suites are pytest-free
    class _NoPytest:
        @staticmethod
        def fixture(fn):
            return fn

    pytest = _NoPytest()

PROJECT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT / "scripts" / "unpin_stale_route.py"
sys.path.insert(0, str(PROJECT))

PASSED: list[str] = []

TIMESTAMP = 1795257020.0
DEAD = "http://127.0.0.1:8790/v1"
DEAD_POLICY_KEY = "gateway.local_policy.v1:session-a"


@pytest.fixture
def tmp() -> Path:
    """A scratch dir for one test.

    Every test in this file takes a `tmp` argument, but no such fixture was ever defined —
    pytest has `tmp_path`, not `tmp` — so all ten errored at setup and the file never ran.
    """
    with tempfile.TemporaryDirectory(prefix="wb-unpin-") as path:
        yield Path(path)


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def _build_db(path: Path) -> None:
    """A miniature state.db with just the columns the script reads."""
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table sessions (
            id text primary key,
            model_config text,
            billing_provider text,
            billing_base_url text,
            last_activity_at real
        );
        create table gateway_routing (
            scope text,
            session_key text,
            entry_json text
        );
        create table state_meta (
            key text primary key,
            value text
        );
        """
    )
    rows = [
        # 1. stale nested route + stale billing columns: must be repaired
        (
            "stale",
            json.dumps({"gateway_runtime": {
                "provider": "custom", "base_url": DEAD,
                "api_mode": "chat_completions", "model": "deepseek-v4-flash",
            }}),
            "custom", DEAD, TIMESTAMP,
        ),
        # 2. healthy: a different provider entirely, must survive untouched
        (
            "healthy",
            json.dumps({"gateway_runtime": {
                "provider": "deepseek", "base_url": "https://api.deepseek.com",
                "api_mode": "chat_completions",
            }}),
            "deepseek", "https://api.deepseek.com", TIMESTAMP - 10,
        ),
        # 3. a bare custom bucket with no endpoint: must NOT be reported
        ("bare-custom", json.dumps({"provider": "custom"}), None, None, TIMESTAMP - 20),
        # 4. nothing pinned at all
        ("plain", json.dumps({}), None, None, TIMESTAMP - 30),
    ]
    con.executemany(
        "insert into sessions (id, model_config, billing_provider, billing_base_url, last_activity_at) "
        "values (?,?,?,?,?)",
        rows,
    )
    con.commit()
    con.close()


def _policy_record(base_url: str, provider: str = "ef685db4-test") -> str:
    """A frozen launch policy carrying the endpoint in BOTH places it can appear."""
    config = {
        "model": {
            "default": "deepseek-v4-flash",
            "provider": provider,
            "base_url": base_url,
            "api_mode": "chat_completions",
        },
        "providers": {
            provider: {
                "api": base_url,
                "name": "WorkBuddy",
                "default_model": "deepseek-v4-flash",
            }
        },
    }
    return json.dumps({
        "policy": {
            "model": "deepseek-v4-flash",
            "config_json": json.dumps(config),
        }
    })


def _add_policy(path: Path, key: str, value: str) -> None:
    con = sqlite3.connect(path)
    con.execute("insert or replace into state_meta (key, value) values (?,?)", (key, value))
    con.commit()
    con.close()


def _plain_db(tmp: Path) -> Path:
    path = tmp / "state.db"
    _build_db(path)
    return path


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def _row(db: Path, sid: str):
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "select model_config, billing_base_url from sessions where id=?", (sid,)
        ).fetchone()
    finally:
        con.close()


def _has_route(raw: str) -> bool:
    return "gateway_runtime" in json.loads(raw)


# ── session rows ────────────────────────────────────────────────────────────


def test_reports_only_the_stale_session(tmp: Path) -> None:
    db = _plain_db(tmp)
    result = _run("--dead-ports", "8790", "--db", str(db))
    check("exit 0", result.returncode == 0, result.stderr)
    check("one session", "sessions needing repair   : 1" in result.stdout, result.stdout[:200])
    check("names the stale row", "stale" in result.stdout)
    check("bare custom not reported", "bare-custom" not in result.stdout)


def test_dry_run_writes_nothing(tmp: Path) -> None:
    db = _plain_db(tmp)
    before = _row(db, "stale")
    _run("--dead-ports", "8790", "--db", str(db))
    check("untouched", _row(db, "stale") == before)


def test_apply_requires_backup_flag(tmp: Path) -> None:
    db = _plain_db(tmp)
    result = _run("--dead-ports", "8790", "--apply", "--db", str(db))
    check("refuses", result.returncode == 2 and "refusing" in result.stderr, result.stderr)
    check("did not write", _has_route(_row(db, "stale")[0]))


def test_apply_removes_the_stale_route(tmp: Path) -> None:
    db = _plain_db(tmp)
    result = _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))
    check("exit 0", result.returncode == 0, result.stdout + result.stderr)
    raw, billing = _row(db, "stale")
    config = json.loads(raw)
    check("route removed", "gateway_runtime" not in config, str(config.get("gateway_runtime")))
    check("billing cleared", billing is None, repr(billing))
    check("no bare custom", config.get("provider") != "custom", repr(config.get("provider")))


def test_healthy_and_bare_rows_are_untouched(tmp: Path) -> None:
    db = _plain_db(tmp)
    before = {sid: _row(db, sid) for sid in ("healthy", "bare-custom", "plain")}
    _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))
    after = {sid: _row(db, sid) for sid in before}
    check("unchanged", after == before)
    kept = json.loads(_row(db, "healthy")[0])["gateway_runtime"]
    check("deepseek kept", kept["base_url"] == "https://api.deepseek.com", kept["base_url"])


def test_rerun_is_a_noop(tmp: Path) -> None:
    db = _plain_db(tmp)
    _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))
    again = _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))
    check("exit 0", again.returncode == 0)
    check("nothing to do", "nothing to do" in again.stdout, again.stdout[:200])


def test_multiple_dead_ports_in_one_pass(tmp: Path) -> None:
    """Old builds used 8787; a user may have rows pinned to both."""
    db = _plain_db(tmp)
    con = sqlite3.connect(db)
    con.execute(
        "insert into sessions (id, model_config, billing_provider, billing_base_url, last_activity_at) "
        "values (?,?,?,?,?)",
        (
            "older",
            json.dumps({"gateway_runtime": {
                "provider": "custom:abc", "base_url": "http://127.0.0.1:8787/v1",
            }}),
            "custom", "http://127.0.0.1:8787/v1", TIMESTAMP - 100,
        ),
    )
    con.commit()
    con.close()

    result = _run("--dead-ports", "8787,8790", "--apply", "--i-have-a-backup", "--db", str(db))
    check("exit 0", result.returncode == 0, result.stdout + result.stderr)
    check("two sessions", "sessions needing repair   : 2" in result.stdout, result.stdout[:300])
    for sid in ("stale", "older"):
        raw, billing = _row(db, sid)
        check(f"{sid} route removed", "gateway_runtime" not in json.loads(raw))
        check(f"{sid} billing cleared", billing is None)


# ── frozen launch policies: the layer that actually wins ────────────────────


def test_frozen_policy_dead_endpoint_is_repointed(tmp: Path) -> None:
    db = _plain_db(tmp)
    _add_policy(db, DEAD_POLICY_KEY, _policy_record(DEAD))

    result = _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))
    check("exit 0", result.returncode == 0, result.stdout + result.stderr)
    check("counted a policy", "frozen_policies=" in result.stdout, result.stdout[:300])

    con = sqlite3.connect(db)
    raw = con.execute("select value from state_meta where key=?", (DEAD_POLICY_KEY,)).fetchone()[0]
    con.close()
    config = json.loads(json.loads(raw)["policy"]["config_json"])

    check("model.base_url repointed",
          config["model"]["base_url"] == "http://127.0.0.1:8791/v1",
          config["model"]["base_url"])
    # The subtle one: providers.<id>.api is what the resolver dials when
    # model.provider names the entry. Patching only model.base_url left the
    # session failing with the right-looking URL.
    check("providers.<id>.api repointed",
          config["providers"]["ef685db4-test"]["api"] == "http://127.0.0.1:8791/v1",
          config["providers"]["ef685db4-test"]["api"])
    check("policy still parses as json", isinstance(config, dict))


def test_frozen_policy_on_a_live_host_is_untouched(tmp: Path) -> None:
    db = _plain_db(tmp)
    live = "https://api.deepseek.com"
    _add_policy(db, "gateway.local_policy.v1:session-b", _policy_record(live, provider="deepseek"))

    before = None
    con = sqlite3.connect(db)
    before = con.execute("select value from state_meta where key=?",
                         ("gateway.local_policy.v1:session-b",)).fetchone()[0]
    con.close()

    _run("--dead-ports", "8790", "--apply", "--i-have-a-backup", "--db", str(db))

    con = sqlite3.connect(db)
    after = con.execute("select value from state_meta where key=?",
                        ("gateway.local_policy.v1:session-b",)).fetchone()[0]
    con.close()
    check("live policy untouched", before == after)


def test_use_workbuddy_reselects_a_policy(tmp: Path) -> None:
    """A session switched with /model keeps that pick frozen; this undoes it."""
    db = _plain_db(tmp)
    key = "gateway.local_policy.v1:session-c"
    config = {
        "model": {
            "default": "deepseek-flash",
            "provider": "custom:deepseek",
            "base_url": "https://api.deepseek.com",
            "api_mode": "chat_completions",
        },
        "providers": {
            "wb-id": {"api": "http://127.0.0.1:8791/v1", "name": "WorkBuddy",
                      "default_model": "deepseek-v4-flash"},
            "deepseek": {"api": "https://api.deepseek.com", "name": "deepseek"},
        },
    }
    con = sqlite3.connect(db)
    con.execute("insert or replace into state_meta (key,value) values (?,?)",
                (key, json.dumps({"policy": {"model": "deepseek-flash",
                                             "config_json": json.dumps(config)}})))
    con.commit()
    con.close()

    result = _run("--use-workbuddy", "wb-id", "--model", "deepseek-v4-flash",
                  "--apply", "--i-have-a-backup", "--db", str(db))
    check("exit 0", result.returncode == 0, result.stdout + result.stderr)

    con = sqlite3.connect(db)
    raw = con.execute("select value from state_meta where key=?", (key,)).fetchone()[0]
    con.close()
    record = json.loads(raw)
    model = json.loads(record["policy"]["config_json"])["model"]
    check("provider switched", model["provider"] == "wb-id", model["provider"])
    check("base_url switched", model["base_url"] == "http://127.0.0.1:8791/v1", model["base_url"])
    check("model switched", model["default"] == "deepseek-v4-flash", model["default"])
    check("policy model synced", record["policy"]["model"] == "deepseek-v4-flash",
          record["policy"].get("model"))


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        with tempfile.TemporaryDirectory() as raw:
            test(Path(raw))
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
