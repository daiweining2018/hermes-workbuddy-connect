"""账号导入/导出：对应上游 `transfer.ts` 的约定。

锚点是上游那五条：错误要带第几项、包装按名字认、`*_raw` 丢掉但保留 `auth_raw`、
预览不回明文、区域闸门必须正向命中。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import transfer  # noqa: E402


PASSED: list[str] = []
SECRET = "tok-do-not-print-8f3a"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def expect_error(name: str, text: str, needle: str) -> None:
    try:
        transfer.parse_transfer_file(text)
    except ValueError as exc:
        check(name, needle in str(exc), f"{needle!r} not in {exc}")
        return
    raise AssertionError(f"{name}: no error raised")


def test_empty_file_is_named() -> None:
    expect_error("empty file", "   ", "空")


def test_invalid_json_is_named() -> None:
    expect_error("bad json", "{nope", "JSON")


def test_wrappers_are_accepted_by_name() -> None:
    record = {"access_token": SECRET, "uid": "u1", "domain": "www.codebuddy.cn"}
    for key in transfer.WRAPPER_KEYS:
        text = json.dumps({key: [record]})
        parsed = transfer.parse_transfer_file(text)
        check(f"wrapper {key}", len(parsed) == 1 and parsed[0]["uid"] == "u1")


def test_wrong_shape_names_what_it_saw() -> None:
    expect_error("wrong shape", json.dumps({"foo": [{"access_token": SECRET}]}), "foo")
    expect_error("wrong shape mentions wrappers", json.dumps({"foo": []}), "records")


def test_non_object_item_names_the_position() -> None:
    expect_error("bad item position", json.dumps([{"access_token": SECRET}, "oops"]), "第 2 项")


def test_redundant_raw_is_stripped_but_auth_raw_survives() -> None:
    record = {
        "access_token": SECRET,
        "quota_raw": {"huge": "x" * 100},
        "usage_raw": {"huge": "y" * 100},
        "auth_raw": {"account": {"uin": "10001"}},
    }
    parsed = transfer.parse_transfer_file(json.dumps([record]))[0]
    check("quota_raw dropped", "quota_raw" not in parsed)
    check("usage_raw dropped", "usage_raw" not in parsed)
    check("auth_raw kept", parsed.get("auth_raw", {}).get("account", {}).get("uin") == "10001")


def test_preview_never_returns_the_token() -> None:
    record = {"access_token": SECRET, "uid": "u1", "nickname": "甲", "domain": "www.codebuddy.cn"}
    info = transfer.preview_transfer_file(json.dumps([record]))
    dumped = json.dumps(info, ensure_ascii=False)
    check("preview has no token", SECRET not in dumped, dumped[:120])
    check("preview has hasToken", info["accounts"][0]["hasToken"] is True)
    check("preview total", info["total"] == 1)


def test_record_without_token_is_skipped() -> None:
    check("no token -> None", transfer.credential_of_record({"uid": "u1"}) is None)
    merged = transfer.merge_records([{"uid": "u1", "domain": "www.codebuddy.cn"}], [0], "cn")
    check("merge skips it", merged["imported"] == 0 and merged["skipped"] == 1, str(merged))


def test_region_gate_requires_a_positive_match() -> None:
    records = [
        {"access_token": SECRET, "uid": "u1", "domain": "www.codebuddy.cn"},      # cn
        {"access_token": SECRET, "uid": "u2", "domain": "www.codebuddy.ai"},      # global
        {"access_token": SECRET, "uid": "u3", "domain": "evil.example"},          # unknown
        {"access_token": SECRET, "uid": "u4", "domain": ""},                      # empty
    ]
    merged = transfer.merge_records(records, [0, 1, 2, 3], "cn")
    check("only cn imported", merged["imported"] == 1, str(merged["reasons"]))
    check("three skipped", merged["skipped"] == 3, str(merged["reasons"]))
    check("unknown domain reported", "未知" in json.dumps(merged["reasons"], ensure_ascii=False))


def test_same_account_overwrites_not_duplicates() -> None:
    first = {"access_token": SECRET, "uid": "u1", "domain": "www.codebuddy.cn"}
    second = {"access_token": "tok-new", "uid": "u1", "domain": "www.codebuddy.cn"}
    merged = transfer.merge_records([first, second], [0, 1], "cn")
    check("one change entry", len(merged["changes"]) == 1, str(merged["changes"].keys()))
    check("last write wins", list(merged["changes"].values())[0]["accessToken"] == "tok-new")


def test_uin_wins_over_uid_for_the_id() -> None:
    with_uin = {"access_token": SECRET, "uid": "u1", "domain": "www.codebuddy.cn",
                "auth_raw": {"account": {"uin": "10001"}}}
    without = {"access_token": SECRET, "uid": "u1", "domain": "www.codebuddy.cn"}
    a = list(transfer.merge_records([with_uin], [0], "cn")["changes"])
    b = list(transfer.merge_records([without], [0], "cn")["changes"])
    check("ids differ when uin is present", a != b, f"{a} vs {b}")
    check("id shape", a[0].startswith("acct_") and len(a[0]) == 5 + 64, a[0])


def test_export_import_round_trip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "vault"
        (src / "accounts").mkdir(parents=True)
        doc = {
            "auth": {"accessToken": SECRET, "refreshToken": "ref-1", "domain": "www.codebuddy.cn"},
            "account": {"uid": "u1", "nickname": "甲", "uin": "10001"},
            "backend": "domestic",
        }
        (src / "accounts" / "account-acct_orig.json").write_text(json.dumps(doc), encoding="utf-8")

        os.environ["WORKBUDDY_STATE_DIR"] = str(src)
        try:
            exported = Path(tmp) / "export.json"
            result = transfer.export_to(exported)
            check("export ok", result["ok"] is True, str(result))
            check("export counted one", result["count"] == 1, str(result))
            payload = json.loads(exported.read_text(encoding="utf-8"))
            check("export is an array", isinstance(payload, list))
            check("expiresAt not invented", "expiresAt" not in payload[0], str(payload[0].keys()))
            check("auth_raw carried", payload[0]["auth_raw"]["account"]["uin"] == "10001")

            # 导入到一个干净目录：文件要落盘、要能回读、id 稳定
            dst = Path(tmp) / "fresh"
            os.environ["WORKBUDDY_STATE_DIR"] = str(dst)
            first = transfer.import_from(exported)
            check("import ok", first["ok"] is True, str(first))
            check("import verified", first["verified"] == 1, str(first))
            written = sorted(p.name for p in (dst / "accounts").glob("account-*.json"))
            check("one file written", len(written) == 1, str(written))

            second = transfer.import_from(exported)
            again = sorted(p.name for p in (dst / "accounts").glob("account-*.json"))
            check("re-import is idempotent", written == again, f"{written} vs {again}")
            check("re-import still ok", second["ok"] is True, str(second))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_import_preview_of_a_bad_file_does_not_write() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            result = transfer.import_from(bad)
            check("bad import refused", result["ok"] is False and "JSON" in result["error"], str(result))
            check("nothing written", not (Path(tmp) / "accounts").exists() or
                  not list((Path(tmp) / "accounts").glob("account-*.json")))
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
