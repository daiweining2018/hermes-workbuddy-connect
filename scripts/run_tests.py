"""Run every standalone test module and print one line per file.

These tests are self-contained scripts (each with its own ``main()``) rather than
pytest cases, so a plain subprocess per file is the honest way to run them: it
also means one file's import error cannot take the rest of the suite down.

Two suites are run, because they check different halves and only both together
catch a feature that was "declared done" without reaching the UI:

  * ``tests/test_*.py``          — backend, contracts, CLI (this interpreter)
  * ``desktop/ui/render_check.mjs`` — the card rendered into a DOM (node)

A Python-only run cannot see a control that never entered the render tree; that
is exactly how two features shipped absent while every test stayed green.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
RENDER_CHECK = ROOT / "desktop" / "ui" / "render_check.mjs"
PY = sys.executable

files = sorted(path for path in TESTS.glob("test_*.py"))
only = sys.argv[1] if len(sys.argv) > 1 else ""

results: list[tuple[str, bool, str, float]] = []


# Windows consoles default to the ANSI code page (GBK here), and a test that prints
# a Chinese message then crashes the RUNNER on an encode error — turning a passing
# suite into a traceback about codecs. Force UTF-8 on our own streams.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - older/redirected streams may not support it
        pass


def record(name: str, ok: bool, tail: str, elapsed: float) -> None:
    results.append((name, ok, tail, elapsed))
    print(f"{'PASS' if ok else 'FAIL'}  {name:<32} {elapsed:5.1f}s  {tail[:80]}", flush=True)


for path in files:
    if only and only not in path.name:
        continue
    started = time.time()
    # A file that imports pytest gets run BY pytest, not by plain `python`. Running it
    # directly skips every `@pytest.fixture` in it — including `_sandbox_env`, which is
    # what points state reads at `.test-state`. Without this the suite reported failures
    # that only existed because the fixtures never ran.
    source = path.read_text(encoding="utf-8", errors="replace")
    uses_pytest = "import pytest" in source or "from pytest" in source
    command = [PY, "-m", "pytest", str(path), "-q"] if uses_pytest else [PY, str(path)]
    proc = subprocess.run(
        command, capture_output=True, text=True,
        encoding="utf-8", errors="replace", cwd=str(ROOT),
    )
    elapsed = time.time() - started
    output = (proc.stdout or "") + (proc.stderr or "")
    tail = [line for line in output.strip().splitlines() if line.strip()][-1:] or [""]
    record(path.name, proc.returncode == 0, tail[0][:110], elapsed)

# The renderer half: does the control actually reach the DOM?
if RENDER_CHECK.is_file() and not only:
    node = shutil.which("node")
    if node is None:
        record(RENDER_CHECK.name, False, "node not found on PATH", 0.0)
    else:
        started = time.time()
        proc = subprocess.run(
            [node, str(RENDER_CHECK)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", cwd=str(ROOT),
        )
        elapsed = time.time() - started
        output = (proc.stdout or "") + (proc.stderr or "")
        tail = [line for line in output.strip().splitlines() if line.strip()][-1:] or [""]
        record(RENDER_CHECK.name, proc.returncode == 0, tail[0][:110], elapsed)

total = len(results)
passed = sum(1 for _, ok, _, _ in results if ok)
print(f"\n{passed}/{total} suites passed")
failed = [name for name, ok, _, _ in results if not ok]
if failed:
    print("failed:", ", ".join(failed))
raise SystemExit(0 if passed == total else 1)
