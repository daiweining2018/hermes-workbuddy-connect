"""Pin the self-start contract: register() alone brings the channel up.

DSH's plugin has no startup step because it lives inside the host process. The
Hermes equivalent is `register()`, which Hermes calls when it loads a plugin — so
that is where our shim must come up, without waiting for a session or a hook.

This test is the one that would have caught the old design: before this change the
shim only started from `on_session_start`, so a freshly opened Hermes had a dark
port until someone sent a message, which read as a WorkBuddy outage.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402



def test_register_starts_the_shim():
    """Calling the plugin's register() with a minimal ctx must leave a live port."""
    plugin = __import__("__init__")  # the plugin package root

    class Ctx:
        """Only what register() touches; anything else is a test-scope failure."""

        def __init__(self):
            self.hooks: list[str] = []
            self.tools: list[str] = []
            self.commands: list[str] = []

        def register_tool(self, **kwargs):
            self.tools.append(kwargs.get("name", ""))

        def register_cli_command(self, **kwargs):
            self.commands.append(kwargs.get("name", ""))

        def register_hook(self, name, callback):
            self.hooks.append(name)

    original_port = shim._state.get("port")
    ctx = Ctx()
    started = time.time()
    plugin.register(ctx)
    elapsed = time.time() - started

    # The hook pair must be present, and the newer one must be among them.
    assert "on_session_open" in ctx.hooks, f"hooks registered: {ctx.hooks}"
    assert "on_session_start" in ctx.hooks, f"hooks registered: {ctx.hooks}"

    # And the port must answer as a direct consequence of register().
    state = shim.status()
    assert state.get("running") is True, state
    assert state.get("port"), state
    # Registering must not hang a host's startup path.
    assert elapsed < 10.0, f"register took {elapsed:.1f}s"


def test_ensure_ready_is_idempotent():
    """Two calls must not bind twice or move the port."""
    plugin = __import__("__init__")
    plugin._ensure_ready(where="test-1")
    first = shim.status().get("port")
    plugin._ensure_ready(where="test-2")
    second = shim.status().get("port")
    assert first == second, f"{first} -> {second}"
    assert first, "no port after two calls"


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
