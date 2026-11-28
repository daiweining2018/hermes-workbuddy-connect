"""Shared test helpers.

Note on isolation: a global autouse state-dir fixture was tried and reverted. Some tests
(``test_units.test_accounts_carry_pool_settings_on_the_direct_branch``,
``test_card_contract``) deliberately read the real local store to prove the direct branch
works against a real-shaped vault; isolating every test turned those into false failures.

So isolation is opt-in per test, via :func:`isolated_state`. The one place that *needs*
it is any test that actually writes credentials — see ``test_import_region.import_with``,
which used to merge fabricated accounts into the real ``direct-accounts.json`` because it
only redirected ``transfer.accounts_dir``.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: Prefixes the suite uses for its throwaway directories.
_SCRATCH_PREFIXES = ("wb-", "wbtest-")


def _remove(path: Path) -> None:
    """Delete a scratch tree, tolerating the Windows sharing violation.

    ``shutil.rmtree`` on Windows raises ``PermissionError`` for a file another handle
    still has open — a state file the test's own reader thread has not closed yet, or
    an antivirus scan that opened it a millisecond ago. Those handles close on their
    own, so a short retry is the fix; ``ignore_errors`` on the last attempt means a
    stubborn leftover cannot turn a green suite red. Leftovers are also why the temp
    dir had tens of thousands of ``wb-state-*`` directories in it: every run leaked one
    per test.
    """
    for delay in (0.0, 0.05, 0.2):
        if delay:
            import time

            time.sleep(delay)
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return


@pytest.fixture(scope="session", autouse=True)
def _sweep_scratch_dirs():
    """Delete the scratch directories *this session* created.

    Before, every ``mkdtemp`` was left behind: a full run leaked ~34 directories and the
    temp dir had accumulated tens of thousands of ``wb-*`` entries.

    Only directories created through ``tempfile.mkdtemp`` while this fixture is active are
    removed. Sweeping every ``wb-*`` entry in the temp dir instead would delete a
    concurrent run's (or the running plugin's) state, and the state dir of a live install
    can legitimately live there.
    """
    created: list[str] = []
    original_mkdtemp = tempfile.mkdtemp

    def recording_mkdtemp(*args, **kwargs):
        path = original_mkdtemp(*args, **kwargs)
        created.append(path)
        return path

    tempfile.mkdtemp = recording_mkdtemp  # type: ignore[assignment]
    try:
        yield
    finally:
        tempfile.mkdtemp = original_mkdtemp  # type: ignore[assignment]
        for raw in created:
            path = Path(raw)
            if path.is_dir() and path.name.startswith(_SCRATCH_PREFIXES):
                _remove(path)


@contextmanager
def isolated_state(root: Path):
    """Point every store at ``root`` for the duration of the block.

    ``WORKBUDDY_STATE_DIR`` is the single switch honoured by ``credentials.state_dir``,
    ``transfer.accounts_dir`` and ``pool.state_path``, so one assignment covers all three
    instead of each module being patched separately (and one being forgotten).
    """
    previous = os.environ.get("WORKBUDDY_STATE_DIR")
    os.environ["WORKBUDDY_STATE_DIR"] = str(root)
    try:
        yield root
    finally:
        if previous is None:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)
        else:
            os.environ["WORKBUDDY_STATE_DIR"] = previous
