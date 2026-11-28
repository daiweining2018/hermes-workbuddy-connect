"""One atomic JSON write, shared by every state file.

Six modules wrote JSON state with a direct `write_text`, and two wrote through a
sibling temp file + `os.replace`. The difference matters only when two writers
overlap, which is exactly the case this plugin creates: the card, the CLI, a
background check-in thread and a timer can all touch the same file.

A direct `write_text` is not atomic — `open(..., "w")` truncates first, so a reader
that arrives mid-write sees a partial document. Every one of those readers treats a
parse failure as "no data", so the observable symptom is not an error: it is a
setting silently reverting, or a pool momentarily appearing empty. That is the worst
kind, because nothing points at the cause.

`write_json` is the temp-file dance `daily_done` and `device` already did by hand, in
one place so the next writer cannot get it subtly wrong:

* write to a sibling temp file in the SAME directory (a cross-device rename fails);
* `fsync` before the rename, so a crash cannot leave the new name pointing at an
  empty file;
* `os.replace`, which is atomic on both POSIX and Windows.

Callers keep their own serialisation choices (indent, sort_keys) by passing the
already-serialised text when they need to.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def write_json(
    target: Path | str,
    data: Any,
    *,
    indent: int | None = 1,
    sort_keys: bool = False,
) -> None:
    """Write `data` as JSON at `target`, atomically.

    The temp file is created in the target's own directory and `fsync`ed before the
    rename: a rename across filesystems is not atomic and raises, and a rename of an
    unflushed file can leave the destination empty after a power loss.

    On Windows `os.replace` raises `PermissionError` when another process has the
    destination open at that instant — a real case here, because the card and the CLI can
    both write. The retry is bounded and only covers that error: a genuine permission
    problem still surfaces, and the data is never partial (the rename either happened or
    did not).
    """
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys)

    # `mkstemp` in the same directory gives a unique name, so two writers racing
    # cannot collide on ".tmp" and hand each other a half-written file.
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temp_name, path)
    except BaseException:
        # Never leave the temp file behind on failure: a directory full of
        # `.name.XXXX.tmp` files is how a later reader mistakes debris for state.
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _replace_with_retry(source: str, target: Path, *, attempts: int = 8) -> None:
    """`os.replace`, retrying the Windows sharing violation.

    `PermissionError` on Windows means another handle had the destination open for a
    moment. It resolves on its own within a few milliseconds, so a short backoff loop is
    the correct fix; anything else is re-raised immediately so a real failure is not
    hidden behind a retry.
    """
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.01 * (attempt + 1))


def read_json(target: Path | str, default: Any = None) -> Any:
    """Read JSON, returning `default` for a missing or unreadable file.

    Deliberately forgiving: every caller treats a broken state file as "no data",
    and raising here would turn a convenience store into a startup failure.
    """
    try:
        return json.loads(Path(target).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
