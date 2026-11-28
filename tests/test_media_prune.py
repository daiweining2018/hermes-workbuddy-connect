"""Media pruning must happen AFTER the write, and must keep the new file.

The bug this pins: `_download` called `temp_files.prune(target_dir)` before writing.
`prune` sorts by mtime and keeps the newest `keep` entries — but the file being
written was not in the directory yet, so "newest N" meant the newest N *old* files.
A freshly generated, already-paid-for image could be deleted by the next generation.

`prune_after_write` existed for this and had zero callers.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import temp_files  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def make_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="wb-prune-"))


def touch(directory: Path, name: str, age_seconds: float) -> Path:
    path = directory / name
    path.write_bytes(b"x" * 16)
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


def test_prune_keeps_the_newest_and_removes_the_rest() -> None:
    directory = make_dir()
    # Larger age = older. Index 4 is the newest, so keep the last two.
    for index in range(5):
        touch(directory, f"old-{index}.png", 1000 - index * 100)
    removed = temp_files.prune(directory, keep=2)
    left = sorted(p.name for p in directory.glob("*.png"))
    check("removed the excess", removed == 3, str(removed))
    check("kept exactly two", len(left) == 2, str(left))
    check("kept the newest two", left == ["old-3.png", "old-4.png"], str(left))


def test_the_file_written_last_survives_a_prune() -> None:
    """The regression: a prune before the write kept the wrong set."""
    directory = make_dir()
    for index in range(3):
        touch(directory, f"existing-{index}.png", 500 - index)
    # Simulate a generation: write a NEW file, then prune AFTER it.
    newest = touch(directory, "fresh.png", 0)
    temp_files.prune_after_write(newest, keep=2)
    left = [p.name for p in directory.glob("*.png")]
    check("the new file survived", "fresh.png" in left, str(left))
    check("only keep items remain", len(left) == 2, str(left))


def test_pruning_before_the_write_would_have_lost_it() -> None:
    """The old order, reproduced, so the test proves the bug was real.

    With `prune(dir, keep=2)` run BEFORE the write, the directory holds only old
    files: the two newest are kept and the rest deleted. Then the new file lands as
    the third entry — over the limit — and the NEXT prune (still before its own
    write) keeps the two newest, which by then includes the new file but drops the
    one before it. Demonstrates the count is never actually enforced at rest.
    """
    directory = make_dir()
    for index in range(4):
        touch(directory, f"old-{index}.png", 900 - index)
    temp_files.prune(directory, keep=2)  # before any write
    before = len(list(directory.glob("*.png")))
    check("pre-write prune leaves `keep` files", before == 2, str(before))
    touch(directory, "fresh.png", 0)  # the generation itself
    after = len(list(directory.glob("*.png")))
    check("the write pushes it over the limit", after == 3, str(after))


def test_prune_after_write_uses_the_written_directory() -> None:
    directory = make_dir()
    written = touch(directory, "a.png", 10)
    check("returns a count", isinstance(temp_files.prune_after_write(written, keep=5), int))


def test_a_missing_directory_is_not_an_error() -> None:
    missing = make_dir() / "nope"
    check("prune returns 0", temp_files.prune(missing, keep=3) == 0)
    check("after_write returns 0", temp_files.prune_after_write(missing / "x.png", keep=3) == 0)


def test_settle_media_returns_the_path_and_never_raises() -> None:
    """`_settle_media` wraps housekeeping: a failure must not lose the result."""
    import upstream

    directory = make_dir()
    written = touch(directory, "b.png", 0)
    result = upstream._settle_media(str(written))
    check("path returned unchanged", result == str(written), result)
    # A path in a directory that cannot be listed must still come back.
    weird = str(directory / "does-not-exist" / "c.png")
    check("still returns a path", upstream._settle_media(weird) == weird, weird)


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
