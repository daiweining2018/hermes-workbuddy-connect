"""Keep the workbuddy shim alive on 127.0.0.1:8791 — with a watchdog.

Replaces `shim_keeper.py`, whose `while True: sleep()` was not a keeper at all.

Three things this learned the hard way (2026-11-22, a ~12-hour outage):

1. **A bare sleep loop is not a keeper.** The shim is an in-process daemon thread;
   it can die while the process keeps sleeping, leaving the port dark with nothing
   noticing. This one health-checks and re-execs after two failures.
2. **`shim.start()` silently falls back to a random port** when 8791 is taken
   (`[port, DEFAULT_PORT, 0]`). Two keepers then both look healthy while one serves
   nothing. Here a bind on any other port is a hard failure, not a shrug.
3. **Two keepers is worse than one.** A single-instance lock makes the second exit.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

#: The deployed plugin directory. Derived rather than hardcoded: a literal
#: `C:\Users\<someone>\...` path only ever works on the machine it was written on, and
#: it leaked that username into a repository meant to be public. `HERMES_HOME` wins
#: when Hermes relocated its home; otherwise the per-platform default.
_HOME = Path.home()
HERMES = Path(os.environ.get("HERMES_HOME") or (_HOME / "AppData/Local/hermes"))
PLUGIN = Path(os.environ.get("WORKBUDDY_PLUGIN_DIR") or (HERMES / "plugins" / "hermes-workbuddy-connect"))
STATE = Path.home() / ".workbuddy2api"
#: Overridable so a cold-start test can prove the boot path on a spare port
#: without touching the port this assistant's own inference runs through.
PORT = int(os.environ.get("WORKBUDDY_SHIM_PORT", "8791"))
HEALTH = f"http://127.0.0.1:{PORT}/health"
MUTEX_PORT = PORT + 2          # bound by the running supervisor; the OS releases it on exit
_MUTEX = None
LOG = STATE / "shim-keeper.log"

sys.path.insert(0, str(PLUGIN))


def log(message: str) -> None:
    stamp = time.strftime("%m-%d %H:%M:%S")
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
    except OSError:
        pass
    print(f"[{stamp}] {message}", flush=True)


def health(timeout: float = 5.0) -> dict | None:
    try:
        with urllib.request.urlopen(HEALTH, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - any failure means "not serving"
        return None


def take_lock() -> bool:
    """Single instance via a socket mutex.

    `os.kill(pid, 0)` is not a liveness check on Windows — it raised OSError for a
    live process, both supervisors took the lock and two watchdogs ran. A bound
    loopback port is the one mutex the OS releases by itself when a process dies.
    """
    global _MUTEX
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", MUTEX_PORT))
        probe.listen(1)
        _MUTEX = probe
        return True
    except OSError:
        try:
            probe.close()
        except OSError:
            pass
        return False


def port_owner() -> str:
    """Which pid holds the listening socket, so a stuck port is one command away."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, timeout=10).stdout
    except Exception:  # noqa: BLE001
        return ""
    for line in out.splitlines():
        if f":{PORT} " in line and "LISTENING" in line:
            parts = line.split()
            if parts:
                return parts[-1]
    return ""


def start_shim() -> bool:
    """Start the shim and insist it landed on 8791."""
    try:
        import shim
    except Exception as exc:  # noqa: BLE001
        log(f"import shim failed: {type(exc).__name__} {exc}")
        return False
    try:
        result = shim.start(PORT)
    except Exception as exc:  # noqa: BLE001
        log(f"shim.start raised: {type(exc).__name__} {exc}")
        return False
    try:
        port = (result or {}).get("port") or shim._state.get("port")
    except Exception:  # noqa: BLE001
        port = None
    if port != PORT:
        log(f"REFUSING: shim bound port {port}, not {PORT} — another process owns it")
        return False
    log(f"shim up on {PORT}: {result}")
    return True


def main() -> int:
    if not take_lock():
        log("another keeper is already running; exiting")
        return 0

    if health() is not None:
        # Someone already serves the port (the gateway can host the shim itself).
        # Watching is still useful: if it dies, we take over on the next miss.
        log("port already served; watching instead of binding")
    elif not start_shim():
        log("could not bind 8791; watching for it to free up")

    failures = 0
    bound = health() is not None
    while True:
        time.sleep(30)
        current = health()
        if current is None and not bound:
            # Cold start after a reboot: the plugin dir may not have been ready yet.
            bound = start_shim()
            current = health() if bound else None
        if current is not None:
            if failures:
                log(f"recovered (version {current.get('version')})")
            failures = 0
            bound = True
            continue
        failures += 1
        log(f"health check failed ({failures}/2)")
        if failures < 2:
            continue
        # Two misses: this process's shim state is unusable. Start clean.
        owner = port_owner()
        if owner:
            log(f"port {PORT} is held by pid {owner} but does not answer — "
                f"that process owns the socket; kill it if the re-exec below cannot take over")
        log("re-exec to recover a dead shim")
        try:
            os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
        except OSError as exc:
            log(f"re-exec failed: {exc}; trying in-process restart")
            failures = 0
            if not start_shim():
                log("in-process restart failed; retrying in 30s")


if __name__ == "__main__":
    raise SystemExit(main())
