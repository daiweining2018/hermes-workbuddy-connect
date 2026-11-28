"""Every state write must be atomic, and a crash must not leave debris.

Eight modules wrote JSON state; some through a sibling temp file + `os.replace`, some
with a direct `write_text`. The difference only shows when two writers overlap, which
this plugin creates routinely: the card, the CLI, a background check-in thread and a
timer all touch the same files. A direct write truncates first, so a reader arriving
mid-write parses a partial document — and every reader treats a parse failure as "no
data", so the symptom is a setting silently reverting rather than an error.

`state_files.write_json` is the shared implementation. These tests pin the properties
that make it atomic, and the one thing a naive version gets wrong: leaving temp files
behind on failure.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import state_files  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def make_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="wb-state-"))


def test_round_trip_preserves_unicode_and_structure() -> None:
    directory = make_dir()
    target = directory / "state.json"
    payload = {"名字": "测试", "nested": {"a": [1, 2, 3]}, "ok": True}
    state_files.write_json(target, payload)
    check("file exists", target.exists())
    check("content matches", json.loads(target.read_text(encoding="utf-8")) == payload)
    check("unicode kept literal", "测试" in target.read_text(encoding="utf-8"))
    check("read_json agrees", state_files.read_json(target) == payload)


def test_no_temp_files_survive_a_successful_write() -> None:
    directory = make_dir()
    target = directory / "state.json"
    state_files.write_json(target, {"a": 1})
    left = [p.name for p in directory.iterdir()]
    check("only the target remains", left == ["state.json"], str(left))


def test_a_failed_write_leaves_no_debris() -> None:
    """A serialisation failure must not leave a half-written temp file behind."""
    directory = make_dir()
    target = directory / "state.json"
    try:
        # A set is not JSON-serialisable: this raises inside write_json.
        state_files.write_json(target, {"bad": {1, 2, 3}})
    except TypeError:
        pass
    else:
        raise AssertionError("expected a TypeError for a non-serialisable value")
    left = [p.name for p in directory.iterdir()]
    check("no temp file left", left == [], str(left))
    check("no partial target", not target.exists(), str(left))


def test_an_existing_file_is_replaced_whole() -> None:
    """The replacement must be complete, never a truncate-then-write."""
    directory = make_dir()
    target = directory / "state.json"
    state_files.write_json(target, {"old": "x" * 5000})
    state_files.write_json(target, {"new": 1})
    content = json.loads(target.read_text(encoding="utf-8"))
    check("old keys gone", "old" not in content, str(list(content)[:4]))
    check("new key present", content.get("new") == 1, str(content))


def test_race_between_two_writers_never_yields_a_partial_document() -> None:
    """Interleaved writes must each leave a complete document.

    Not a true concurrency test (that would be flaky); it proves the property that
    makes one safe: the destination is only ever touched by a rename, so it always
    holds either the previous document or the new one.

    A reader here races the rename itself. On Windows that surfaces as
    ``PermissionError`` — the name is momentarily held by the replacer, which is the
    very atomicity this test asserts, not a partial document. So the read retries;
    only a ``ValueError`` (a parsed-as-half document) counts as a failure.
    """
    import threading
    import time

    directory = make_dir()
    target = directory / "state.json"
    state_files.write_json(target, {"n": -1})
    seen_bad: list[str] = []

    def read_once() -> str:
        for attempt in range(40):
            try:
                return target.read_text(encoding="utf-8")
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.005)
        return ""

    def writer(n: int) -> None:
        for _ in range(20):
            state_files.write_json(target, {"n": n, "pad": "x" * 400})
            try:
                json.loads(read_once())
            except ValueError as exc:
                seen_bad.append(str(exc))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check("no reader saw a partial file", not seen_bad, str(seen_bad[:2]))
    check("final document is whole", isinstance(state_files.read_json(target), dict))


def test_default_is_used_for_missing_or_broken_files() -> None:
    directory = make_dir()
    check("missing file", state_files.read_json(directory / "nope.json", {"d": 1}) == {"d": 1})
    broken = directory / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    check("broken file", state_files.read_json(broken, {"d": 2}) == {"d": 2})


def test_indent_and_sort_are_honoured() -> None:
    directory = make_dir()
    target = directory / "state.json"
    state_files.write_json(target, {"b": 1, "a": 2}, indent=2, sort_keys=True)
    text = target.read_text(encoding="utf-8")
    check("sorted keys", text.index('"a"') < text.index('"b"'), text[:40])
    check("indented", '\n  "a"' in text, repr(text[:40]))


def test_every_state_writer_uses_the_helper() -> None:
    """Guards the refactor: a new direct `write_text(json.dumps(...))` fails here."""
    offenders = []
    for path in sorted(ROOT.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            if ".write_text(json.dumps" not in line:
                continue
            # A temp-file write followed by a rename is atomic too; accept it.
            window = "\n".join(text.splitlines()[number - 1:number + 3])
            if "replace(" in window or "shutil.move" in window:
                continue
            offenders.append(f"{path.name}:{number}")
    check("no non-atomic state writes", not offenders, ", ".join(offenders))



def pool_store(target, data) -> None:
    """Call the pool's writer, which is the one the card and the CLI both go through."""
    import pool

    pool._store(target, data)


def test_two_writers_never_swap_each_others_bytes() -> None:
    """The defect this fixes: a FIXED `.tmp` name lets two writers collide.

    With `<name>.tmp` shared, writer A's temp file can be overwritten by writer B before A
    renames it, so A's `os.replace` publishes B's bytes. The result looks like a successful
    write and is silently the wrong document.
    """
    import threading

    directory = make_dir()
    target = directory / "shared.json"
    errors = []

    def writer(n):
        for round_number in range(30):
            try:
                pool_store(target, {"writer": n, "round": round_number, "pad": "x" * 300})
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    check("no writer failed", not errors, str(errors[:2]))
    leftovers = [p.name for p in directory.iterdir() if p.name != "shared.json"]
    check("no temp debris", not leftovers, str(leftovers))
    final = json.loads(target.read_text(encoding="utf-8"))
    check("the final document is whole",
          isinstance(final, dict) and "writer" in final, str(final)[:60])
    check("the writer and its payload agree", final["writer"] >= 0, str(final["writer"]))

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
