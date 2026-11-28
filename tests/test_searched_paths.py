"""The probed-path list: what it shows, what it hides, and why.

Anchors are upstream `searched-paths.ts`: `missing` is hidden by default because it is
the normal state of most candidates; everything else is a finding and always shown;
when there are no findings the absent list IS the explanation and opens directly.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import searched_paths  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def item(reason: str, source: str = "dsh", path: str = "/x") -> dict:
    return {"reason": reason, "source": source, "path": path}


# ── partitioning ─────────────────────────────────────────────────────────────


def test_findings_are_always_shown_and_absences_are_not() -> None:
    view = searched_paths.searched_view([
        item("encrypted"), item("missing"), item("invalid"),
        item("unreadable"), item("wrong-region"), item("missing", path="/y"),
    ])
    check("four findings", len(view["interesting"]) == 4, str(len(view["interesting"])))
    check("two absences", len(view["missing"]) == 2, str(len(view["missing"])))
    check("total counts everything", view["total"] == 6, str(view["total"]))
    check("absences stay collapsed when there are findings", view["missingOpen"] is False)


def test_no_findings_opens_the_absent_list() -> None:
    view = searched_paths.searched_view([item("missing"), item("missing", path="/y")])
    check("nothing interesting", view["interesting"] == [])
    check("absent list opens", view["missingOpen"] is True)


def test_probe_order_is_preserved() -> None:
    rows = [item("encrypted", path="/first"), item("invalid", path="/second"),
            item("unreadable", path="/third")]
    view = searched_paths.searched_view(rows)
    check("order kept", [r["path"] for r in view["interesting"]] == ["/first", "/second", "/third"],
          str([r["path"] for r in view["interesting"]]))


def test_empty_input_is_not_an_error() -> None:
    for value in (None, [], [None, 3, "x"]):
        view = searched_paths.searched_view(value)
        check(f"empty survives {type(value).__name__}", view["total"] == 0 and view["interesting"] == [])


# ── labels ───────────────────────────────────────────────────────────────────


def test_every_reason_has_a_label_and_none_falls_through() -> None:
    # Every real reason must have its own non-empty label. `invalid` legitimately equals
    # the fallback — the fallback IS the invalid label — so the assertion is about
    # coverage, not about uniqueness.
    for reason in ("missing", "unreadable", "invalid", "encrypted", "wrong-region", "ok"):
        label = searched_paths.reason_label(reason)
        check(f"label for {reason}", bool(label), repr(label))
    check("the fallback is the invalid label",
          searched_paths.reason_label("__nope__") == searched_paths.REASON_LABELS["invalid"],
          searched_paths.reason_label("__nope__"))
    check("findings differ from absences",
          searched_paths.reason_label("missing") != searched_paths.reason_label("encrypted"))


def test_reason_line_names_the_source_and_the_reason() -> None:
    line = searched_paths.reason_line(item("encrypted", source="desktop"))
    check("names the store", "桌面端" in line, line)
    check("names the reason", "已加密" in line, line)
    line2 = searched_paths.reason_line(item("missing", source="dsh"))
    check("dsh source", "插件" in line2, line2)


# ── the paragraph ───────────────────────────────────────────────────────────


def test_notice_says_the_situation_not_the_paths() -> None:
    with_findings = searched_paths.signed_out_notice(
        searched_paths.searched_view([item("encrypted"), item("missing")]))
    check("points at the list", "下面" in with_findings, with_findings)

    only_missing = searched_paths.signed_out_notice(
        searched_paths.searched_view([item("missing")]))
    check("mentions probing", "探测" in only_missing, only_missing)

    nothing = searched_paths.signed_out_notice(searched_paths.searched_view([]))
    check("says nothing was probed", "没有探测到" in nothing, nothing)


# ── probing real paths ──────────────────────────────────────────────────────


def test_probe_classifies_real_files() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            base = Path(tmp)
            (base / "direct-accounts.json").write_text('{"accounts": []}', encoding="utf-8")
            result = searched_paths.probe_paths("cn")
            check("probe ok", result.get("ok") is True)
            check("every item has a label", all(item.get("reasonLabel") for item in result["items"]),
                  str([i.get("reason") for i in result["items"]]))
            check("every item has a source label",
                  all(item.get("sourceLabel") for item in result["items"]))
            check("notice present", bool(result.get("notice")))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_an_unreadable_file_is_reported_not_raised() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            # A directory where a file is expected: probing must classify it, not crash.
            (Path(tmp) / "accounts").mkdir()
            result = searched_paths.probe_paths("cn")
            check("still ok", result.get("ok") is True)
            reasons = {item["reason"] for item in result["items"]}
            check("classified something", bool(reasons), str(reasons))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
