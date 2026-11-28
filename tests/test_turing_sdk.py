"""What the SDK port must get right, tested without a desktop app installed.

The rule this file is built around: **a suite that fakes the SDK proves nothing
about the SDK.** So nothing here calls the real `turing_sdk.run_worker` — every
case either tests the pure discovery/mapping logic with injected paths, or tests
the worker protocol against a stub `node` that prints a canned answer. What that
buys: CI and a maintainer's laptop both run these, and a regression in the
decision logic fails here rather than only on a machine with WorkBuddy installed.

The one thing deliberately NOT tested is "does the vendor's native module
actually load" — that needs the app, and it is a `probe` on a real install, not
an assertion a test can make portable.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import turing_sdk  # noqa: E402


class HostTripleTest(unittest.TestCase):
    """`bundle` is `platform-arch`, in Node's vocabulary, not Python's."""

    def test_arch_names_are_node_spelling(self) -> None:
        # `platform.machine()` on this host answers `AMD64`; the triple uses `x64`.
        # Both name one architecture, and printing both would look like two hosts.
        self.assertEqual(turing_sdk.node_arch(), "x64")

    def test_platform_is_node_spelling(self) -> None:
        self.assertEqual(turing_sdk.node_platform(), "win32")

    def test_bundle_is_a_host_triple_not_a_version(self) -> None:
        bundle = turing_sdk.bundle_id()
        self.assertRegex(bundle, r"^(win32|darwin|linux)-(x64|arm64|ia32|unknown)$")
        # The regression this guards: the row once showed the plugin version
        # (`0.33.0`) because it was filled from `plugin_version.VERSION`, which
        # answers "which plugin" while the row asks "which host".
        self.assertNotRegex(bundle, r"^\d+\.\d+")


class DiscoveryTest(unittest.TestCase):
    """Discovery must find a real install shape, and must not invent one."""

    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name)
                       for name in (turing_sdk.SDK_DIR_ENV, "LOCALAPPDATA",
                                    "ProgramFiles", "ProgramFiles(x86)")}
        for name in self._saved:
            os.environ.pop(name, None)

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _layout(self, root: str) -> str:
        """Build the install shape the desktop app actually uses."""
        sdk_dir = os.path.join(root, "WorkBuddy", "resources",
                               "app.asar.unpacked", "native", "turing-sdk")
        os.makedirs(os.path.join(sdk_dir, "build", "Release"), exist_ok=True)
        Path(sdk_dir, "build", "Release", "turing_sdk.node").write_bytes(b"\x00")
        return sdk_dir

    def test_finds_a_default_per_machine_layout(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            expected = self._layout(root)
            os.environ["ProgramFiles"] = root
            self.assertEqual(
                turing_sdk.discover_dir(platform="win32", registry_dirs=[]), expected)

    def test_explicit_override_wins(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            explicit = self._layout(root)
            os.environ[turing_sdk.SDK_DIR_ENV] = explicit
            os.environ["ProgramFiles"] = "Z:\\not-there"
            self.assertEqual(
                turing_sdk.discover_dir(platform="win32", registry_dirs=[]), explicit)

    def test_a_directory_without_the_binding_is_not_usable(self) -> None:
        # A half-unpacked install leaves the folder behind with nothing loadable.
        # Counting the folder as a hit makes the panel say "broken SDK" when the
        # truth is "incomplete install" — a different fix.
        with tempfile.TemporaryDirectory() as root:
            sdk_dir = os.path.join(root, "WorkBuddy", "resources",
                                   "app.asar.unpacked", "native", "turing-sdk")
            os.makedirs(sdk_dir, exist_ok=True)
            os.environ["ProgramFiles"] = root
            self.assertEqual(
                turing_sdk.discover_dir(platform="win32", registry_dirs=[]), "")

    def test_no_install_answers_empty_not_a_guess(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            os.environ["ProgramFiles"] = root
            self.assertEqual(
                turing_sdk.discover_dir(platform="win32", registry_dirs=[]), "")

    def test_registry_dirs_are_searched_after_the_default_layouts(self) -> None:
        # An app on a second drive is installed and signed in while every default
        # path misses. That registry hop is the only way to find it, so it must
        # actually contribute a candidate.
        #
        # The registry returns the directory that CONTAINS the executable (that is
        # what `DisplayIcon`/`InstallLocation` are anchored to), so the seam takes
        # that same shape — not a base to append `Programs\WorkBuddy` to.
        with tempfile.TemporaryDirectory() as root:
            drive = os.path.join(root, "elsewhere")
            expected = self._layout(drive)
            os.environ["ProgramFiles"] = os.path.join(root, "empty")
            self.assertEqual(
                turing_sdk.discover_dir(platform="win32",
                                        registry_dirs=[os.path.join(drive, "WorkBuddy")]),
                expected)

    def test_the_declared_binding_shape_is_what_discovery_checks(self) -> None:
        # `BINDING_PARTS` is the one place the loadable-module path is spelled.
        # If discovery checked a different path than the loader loads, "found" and
        # "loadable" would drift apart and every failure would look like an
        # install problem.
        self.assertEqual(turing_sdk.BINDING_PARTS,
                         ("build", "Release", "turing_sdk.node"))

    def test_missing_binding_helper_distinguishes_parts(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            sdk_dir = self._layout(root)
            self.assertTrue(turing_sdk.has_binding(sdk_dir))
            os.remove(os.path.join(sdk_dir, "build", "Release", "turing_sdk.node"))
            self.assertFalse(turing_sdk.has_binding(sdk_dir))


class RuntimeFallbackTest(unittest.TestCase):
    """The distribution case: WorkBuddy Desktop installed, no separate Node.

    This is the assumption the whole plugin is shipped on — "users will have the
    desktop app". Electron carries a full Node runtime inside the app binary and
    only needs `ELECTRON_RUN_AS_NODE=1` to act like `node`. Without that step a
    user with the requirement met would still see `no-node`, which reads as a
    broken plugin.
    """

    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name)
                       for name in ("PATH", "WORKBUDDY_NODE_BINARY",
                                    turing_sdk.SDK_DIR_ENV)}

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_app_binary_is_used_when_path_has_no_node(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            # Build an install shape with a stand-in executable.
            install = os.path.join(root, "WorkBuddy")
            sdk_dir = os.path.join(install, "resources", "app.asar.unpacked",
                                   "native", "turing-sdk")
            os.makedirs(os.path.join(sdk_dir, "build", "Release"), exist_ok=True)
            Path(sdk_dir, "build", "Release", "turing_sdk.node").write_bytes(b"\x00")
            Path(install, "WorkBuddy.exe").write_bytes(b"stub")

            os.environ["PATH"] = ""
            os.environ.pop("WORKBUDDY_NODE_BINARY", None)
            runtime, env = turing_sdk._node_runtime(sdk_dir)
            self.assertEqual(runtime, str(Path(install, "WorkBuddy.exe")))
            # The flag is not optional: without it the app opens a window and the
            # worker never runs.
            self.assertEqual(env.get("ELECTRON_RUN_AS_NODE"), "1")

    def test_path_node_wins_over_the_app_binary(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            # On Windows `shutil.which` appends each `PATHEXT` suffix, so the file
            # must be named `node.exe`; a bare `node` is invisible to the lookup
            # and the Electron branch would answer instead — making this test
            # assert the opposite of its name.
            name = "node.exe" if os.name == "nt" else "node"
            fake_node = Path(root, name)
            fake_node.write_bytes(b"#!/bin/sh\n")
            fake_node.chmod(0o755)
            os.environ["PATH"] = str(root)
            os.environ.pop("WORKBUDDY_NODE_BINARY", None)
            runtime, env = turing_sdk._node_runtime("")
            self.assertEqual(Path(runtime).name.lower(), name.lower())
            # A real `node` needs no flag; only Electron does.
            self.assertEqual(env, {})

    def test_the_app_binary_never_runs_without_the_node_flag(self) -> None:
        # Guards the failure mode that reads as "the plugin opened a window and
        # hung": an Electron binary invoked without the flag is a GUI app.
        with tempfile.TemporaryDirectory() as root:
            install = os.path.join(root, "WorkBuddy")
            sdk_dir = os.path.join(install, "resources", "app.asar.unpacked",
                                   "native", "turing-sdk")
            os.makedirs(os.path.join(sdk_dir, "build", "Release"), exist_ok=True)
            Path(sdk_dir, "build", "Release", "turing_sdk.node").write_bytes(b"\x00")
            Path(install, "WorkBuddy.exe").write_bytes(b"stub")
            os.environ["PATH"] = ""
            os.environ.pop("WORKBUDDY_NODE_BINARY", None)
            runtime, env = turing_sdk._node_runtime(sdk_dir)
            self.assertTrue(runtime.endswith("WorkBuddy.exe"))
            self.assertEqual(env.get("ELECTRON_RUN_AS_NODE"), "1")

    def test_a_non_install_sdk_dir_yields_no_executable(self) -> None:
        # A string replace of `resources` on a path that does not contain it would
        # invent an install root; walking up must not.
        self.assertEqual(turing_sdk._app_executable_from_sdk_dir("/tmp/whatever"), "")
        self.assertEqual(turing_sdk._app_executable_from_sdk_dir(""), "")


class WorkerProtocolTest(unittest.TestCase):
    """`run_worker` must turn every failure into a value, never an exception.

    A stub `node` stands in for the runtime: the point is the parent's handling
    of exit codes and malformed output, which is what actually breaks in the
    field. The real module is never loaded.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def _stub_node(self, body: str) -> str:
        """A fake `node` that ignores its argv and prints `body`."""
        script = Path(self.root, "node_stub.py")
        script.write_text(body, encoding="utf-8")
        wrapper = Path(self.root, "node.bat")
        # `python <script>` as the runtime: `run_worker` only cares that the
        # process starts and says something.
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
                           encoding="utf-8")
        os.environ["WORKBUDDY_NODE_BINARY"] = str(wrapper)
        self.addCleanup(os.environ.pop, "WORKBUDDY_NODE_BINARY", None)
        return str(wrapper)

    def test_a_good_answer_is_parsed(self) -> None:
        self._stub_node('print(\'{"ok": true, "token": "v3:abc"}\')\n')
        answer = turing_sdk.run_worker("token", sdk_dir=self.root)
        self.assertTrue(answer.get("ok"))
        self.assertEqual(answer.get("token"), "v3:abc")

    def test_a_leading_noise_line_does_not_break_parsing(self) -> None:
        # A runtime can print a deprecation warning above the answer; the answer
        # is still the last complete object.
        self._stub_node(
            'print("ExperimentalWarning: something")\n'
            "print('{\"ok\": true, \"token\": \"v3:abc\"}')\n")
        answer = turing_sdk.run_worker("token", sdk_dir=self.root)
        self.assertEqual(answer.get("token"), "v3:abc")

    def test_no_output_is_a_structured_failure(self) -> None:
        self._stub_node("pass\n")
        answer = turing_sdk.run_worker("token", sdk_dir=self.root)
        self.assertFalse(answer.get("ok"))
        self.assertEqual(answer.get("reason"), "no-answer")

    def test_a_missing_directory_short_circuits(self) -> None:
        answer = turing_sdk.run_worker("token", sdk_dir="")
        self.assertFalse(answer.get("ok"))
        self.assertEqual(answer.get("reason"), "no-dir")

    def test_no_runtime_is_a_structured_failure(self) -> None:
        # With no `node` on PATH the runtime chain falls through to the desktop
        # app's own Electron binary, so on a host that HAS WorkBuddy installed the
        # answer is `load-failed` (the stub SDK dir is not loadable) rather than
        # `no-node`. Either way it must be a structured reason, never an exception
        # — which is the property under test.
        os.environ["WORKBUDDY_NODE_BINARY"] = str(Path(self.root, "nope"))
        self.addCleanup(os.environ.pop, "WORKBUDDY_NODE_BINARY", None)
        saved = os.environ.get("PATH", "")
        os.environ["PATH"] = ""
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        answer = turing_sdk.run_worker("token", sdk_dir=self.root)
        self.assertFalse(answer.get("ok"))
        self.assertIn(answer.get("reason"), ("no-node", "load-failed", "no-answer"))

    def test_the_child_environment_is_a_whitelist(self) -> None:
        # The parent holds this plugin's credentials. A child that needs a
        # network stack and a system DLL has no business seeing them.
        os.environ["WORKBUDDY_TEST_SECRET"] = "must-not-leak"
        self.addCleanup(os.environ.pop, "WORKBUDDY_TEST_SECRET", None)
        env = turing_sdk._child_env(self.root, timeout_ms=1000, channel_id="1",
                                    product_name="p", product_version="v",
                                    keychain_storage=False)
        self.assertNotIn("WORKBUDDY_TEST_SECRET", env)
        self.assertEqual(env["TURING_SDK_DIR"], self.root)
        # Always an explicit boolean: macOS's binding rejects anything else.
        self.assertEqual(env["TURING_KEYCHAIN_STORAGE"], "0")

    def test_timeout_is_reported_not_raised(self) -> None:
        self._stub_node("import time\ntime.sleep(30)\n")
        answer = turing_sdk.run_worker("token", sdk_dir=self.root, timeout_ms=300)
        self.assertFalse(answer.get("ok"))
        self.assertEqual(answer.get("reason"), "timeout")


class MaskTest(unittest.TestCase):
    """The token must never appear whole in anything a user can screenshot."""

    def test_scheme_kept_payload_hidden(self) -> None:
        masked = turing_sdk.mask("v3:AAAABBBBCCCC")
        self.assertTrue(masked.startswith("v3:"))
        self.assertNotIn("AAAA", masked)

    def test_short_or_empty_is_safe(self) -> None:
        self.assertEqual(turing_sdk.mask(""), "")
        self.assertNotIn("zzz", turing_sdk.mask("zzz"))


class ProbeStateTest(unittest.TestCase):
    """`probe` must separate the three states the panel has to tell apart."""

    def setUp(self) -> None:
        self._saved = {name: os.environ.get(name)
                       for name in (turing_sdk.SDK_DIR_ENV, "ProgramFiles",
                                    "LOCALAPPDATA", "ProgramFiles(x86)")}
        for name in self._saved:
            os.environ.pop(name, None)
        turing_sdk.clear_cache()

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        turing_sdk.clear_cache()

    def test_no_install_is_missing_not_error(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            os.environ["ProgramFiles"] = root
            checked = turing_sdk.probe(allow_disabled=True, registry_dirs=[])
            self.assertEqual(checked["state"], "missing")
            self.assertIn("未在本机找到", checked["reason"])

    def test_a_directory_without_the_binding_is_error(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            sdk_dir = os.path.join(root, "turing-sdk")
            os.makedirs(sdk_dir, exist_ok=True)
            os.environ[turing_sdk.SDK_DIR_ENV] = sdk_dir
            checked = turing_sdk.probe(allow_disabled=True)
            self.assertEqual(checked["state"], "error")
            self.assertIn("原生模块", checked["reason"])

    def test_the_switch_off_answers_disabled(self) -> None:
        # `disabled` is not a failure state: turning the switch off is an explicit
        # choice, and a red error row for it tells the user to fix nothing.
        with tempfile.TemporaryDirectory() as root:
            os.environ["ProgramFiles"] = root
            saved = turing_sdk.enabled
            turing_sdk.enabled = lambda: False  # type: ignore[assignment]
            self.addCleanup(setattr, turing_sdk, "enabled", saved)
            checked = turing_sdk.probe(registry_dirs=[])
            self.assertEqual(checked["state"], "disabled")


class ReportShapeTest(unittest.TestCase):
    """The panel reads one producer; its shape must stay what the card expects."""

    def setUp(self) -> None:
        # The shape must not depend on this host's switch: a suite that only
        # passes with the feature on is a suite that fails on a fresh install.
        saved = turing_sdk.enabled
        turing_sdk.enabled = lambda: True  # type: ignore[assignment]
        self.addCleanup(setattr, turing_sdk, "enabled", saved)
        turing_sdk.clear_cache()
        self.addCleanup(turing_sdk.clear_cache)

    def test_report_carries_the_triple_and_a_masked_token_only(self) -> None:
        report = turing_sdk.report()
        for key in ("state", "bundle", "platform", "arch", "runtime", "token"):
            self.assertIn(key, report)
        self.assertRegex(report["bundle"], r"^(win32|darwin|linux)-\w+$")
        # Never the bytes: `report()` feeds a page that gets screenshotted.
        self.assertNotIn("token", report["token"])
        self.assertIn("masked", report["token"])


class TokenCacheTest(unittest.TestCase):
    """A cached failure must actually be cached — it used to be paid every request.

    `read_token` wrote a failure row into `_CACHE` and back-dated it so a reader could
    subtract its way to a 60-second window, but the read guard only accepted rows with
    `state == "ok"`. So the write was dead: with `RUN_TIMEOUT_MS` at 15s and the device
    tier in the request path, a broken install meant a 15-second stall on every request
    while the comment promised otherwise.
    """

    def setUp(self) -> None:
        saved_dir, saved_enabled = turing_sdk.discover_dir, turing_sdk.enabled
        turing_sdk.enabled = lambda: True  # type: ignore[assignment]
        turing_sdk.discover_dir = lambda **_: r"C:\fake\sdk"  # type: ignore[assignment]
        turing_sdk.clear_cache()
        self.calls = 0
        self.addCleanup(setattr, turing_sdk, "discover_dir", saved_dir)
        self.addCleanup(setattr, turing_sdk, "enabled", saved_enabled)
        self.addCleanup(turing_sdk.clear_cache)

    def _stub(self, **answer: object) -> None:
        def run(mode: str, **_: object) -> dict[str, object]:
            self.calls += 1
            return dict(answer)
        turing_sdk.run_worker = run  # type: ignore[assignment]
        self.addCleanup(setattr, turing_sdk, "run_worker", turing_sdk.run_worker)

    def test_a_failure_is_cached_for_its_short_window(self) -> None:
        self._stub(ok=False, reason="boom", message="模拟失败")
        out = {}
        for _ in range(5):
            out = turing_sdk.read_token()
        self.assertEqual(self.calls, 1, "a cached failure still ran the worker")
        self.assertEqual(out.get("state"), "error")

    def test_a_failure_is_retried_once_the_window_passes(self) -> None:
        # The other half of the rule: caching a failure forever would hide a fix.
        self._stub(ok=False, reason="boom", message="模拟失败")
        turing_sdk.read_token()
        turing_sdk._CACHE["at"] = time.time() - (turing_sdk.FAILURE_TTL_MS / 1000.0) - 1
        self.calls = 0
        turing_sdk.read_token()
        self.assertEqual(self.calls, 1)

    def test_a_success_is_cached_for_the_full_window(self) -> None:
        self._stub(ok=True, token="v3:abcdef123456")
        for _ in range(5):
            turing_sdk.read_token()
        self.assertEqual(self.calls, 1)

    def test_force_bypasses_both_windows(self) -> None:
        self._stub(ok=True, token="v3:abcdef123456")
        turing_sdk.read_token()
        turing_sdk.read_token(force=True)
        self.assertEqual(self.calls, 2)

    def test_a_missing_install_does_not_run_the_worker_at_all(self) -> None:
        turing_sdk.discover_dir = lambda **_: ""  # type: ignore[assignment]
        self._stub(ok=True, token="v3:abcdef123456")
        out = {}
        for _ in range(5):
            out = turing_sdk.read_token()
        self.assertEqual(self.calls, 0)
        self.assertEqual(out.get("state"), "missing")


if __name__ == "__main__":
    unittest.main(verbosity=2)
