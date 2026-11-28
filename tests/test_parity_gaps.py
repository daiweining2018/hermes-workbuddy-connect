"""补齐的四个小模块：原生模态、临时文件清理、自动签到、凭据恢复建议。

每个都对着上游同名模块的规则写，锚点写在各用例的 docstring 里。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import auto_checkin  # noqa: E402
import credential_recovery  # noqa: E402
import credentials  # noqa: E402
import native_modality  # noqa: E402
import temp_files  # noqa: E402
import upstream  # noqa: E402


PASSED: list[str] = []
TOKEN = "tok-do-not-print"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


# ── native-modality：精确 id、不猜、平台可否决 ────────────────────────────────


def test_modality_is_exact_match_only() -> None:
    check("documented text", native_modality.native_modality_of("glm-5.2") == "text")
    check("documented multimodal", native_modality.native_modality_of("kimi-k3-1") == "multimodal")
    check("router", native_modality.native_modality_of("auto") == "router")
    check("default-model is a router too", native_modality.native_modality_of("default-model") == "router")
    check("brand new id stays unknown", native_modality.native_modality_of("glm-9-unreleased") == "unknown")
    check("family does not leak", native_modality.native_modality_of("hy4-preview") == "unknown",
          "hy4-preview 曾被记为 text，GA 的 id 不许继承")


def test_image_default_respects_the_platform_veto() -> None:
    check("multimodal pre-checked", native_modality.image_default_for("kimi-k3-1", True) is True)
    check("text not pre-checked", native_modality.image_default_for("glm-5.2", True) is False)
    check("unknown not pre-checked", native_modality.image_default_for("glm-9", True) is False)
    check("platform false vetoes multimodal", native_modality.image_default_for("kimi-k3-1", False) is False)


def test_apply_to_only_rewrites_what_it_knows() -> None:
    caps = {
        "kimi-k3-1": {"supports_vision": True},
        "glm-5.2": {"supports_vision": True},
        "glm-9": {"supports_vision": True},
    }
    native_modality.apply_to(caps)
    check("multimodal stays true", caps["kimi-k3-1"]["supports_vision"] is True)
    check("text becomes false", caps["glm-5.2"]["supports_vision"] is False)
    check("unknown untouched", caps["glm-9"]["supports_vision"] is True)
    check("unknown marked unverified", caps["glm-9"]["vision_verified"] is False)
    check("known marked verified", caps["glm-5.2"]["vision_verified"] is True)


# ── temp-files：按 mtime 保留最新 N 个，只碰指定扩展名 ────────────────────────


def test_prune_keeps_the_newest_and_only_media() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        base = time.time() - 1000
        for index in range(25):
            path = directory / f"img-{index:02d}.png"
            path.write_bytes(b"x")
            os.utime(path, (base + index, base + index))
        keeper = directory / "notes.txt"
        keeper.write_bytes(b"keep me")
        removed = temp_files.prune(directory, keep=20)
        check("removed five", removed == 5, str(removed))
        left = sorted(p.name for p in directory.glob("*.png"))
        check("twenty kept", len(left) == 20, str(len(left)))
        check("oldest went first", "img-00.png" not in left and "img-04.png" not in left, str(left[:3]))
        check("newest survived", "img-24.png" in left)
        check("other extensions untouched", keeper.is_file())


def test_prune_is_quiet_about_a_missing_directory() -> None:
    check("missing dir is zero", temp_files.prune(Path(tempfile.gettempdir()) / "no-such-wb-dir") == 0)


def test_prune_is_quiet_when_under_the_limit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for index in range(3):
            (directory / f"a{index}.mp4").write_bytes(b"x")
        check("nothing removed", temp_files.prune(directory, keep=20) == 0)


# ── auto-checkin：默认关、幂等、状态确认 ─────────────────────────────────────


def _seed_store(tmp: Path, *, enterprise: str = "") -> None:
    accounts = tmp / "accounts"
    accounts.mkdir(parents=True, exist_ok=True)
    doc = {
        "auth": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400},
        "account": {"uid": "u1", "uin": "10001", "nickname": "甲",
                    **({"enterpriseId": enterprise} if enterprise else {})},
        "backend": "domestic",
    }
    (accounts / "account-acct_a.json").write_text(json.dumps(doc), encoding="utf-8")
    credentials.seed()


def test_auto_checkin_is_off_by_default() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            check("off by default", auto_checkin.enabled() is False)
            result = auto_checkin.run()
            check("skips while off", result.get("skipped") == "auto_checkin 未开启", str(result))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_auto_checkin_marks_done_once() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            # `set_enabled` writes a persistent flag, so it survives this test and
            # flips the next one's branch ("auto_checkin 未开启" vs a real run).
            # Pin the previous value and put it back — a global switch is state.
            was_enabled = auto_checkin.enabled()
            auto_checkin.set_enabled(True)
            original_status = upstream.checkin_status
            original_checkin = upstream.checkin
            upstream.checkin_status = lambda *_a, **_k: {"ok": True, "today_checked_in": False,
                                                         "streak_days": 1, "total_credits": 100}
            upstream.checkin = lambda *_a, **_k: {"ok": True, "checked": True, "today_credit": 100,
                                                  "streak_days": 1, "total_credits": 100}
            try:
                first = auto_checkin.run()
                check("first run checks in", first.get("ok") is True and first.get("checked") is True, str(first))
                second = auto_checkin.run()
                check("second run is a no-op", second.get("skipped") == "今天已经做过", str(second))
            finally:
                auto_checkin.set_enabled(was_enabled)
                upstream.checkin_status = original_status
                upstream.checkin = original_checkin
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_auto_checkin_reports_unconfirmed_writes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            was_enabled = auto_checkin.enabled()
            auto_checkin.set_enabled(True)
            original_status = upstream.checkin_status
            original_checkin = upstream.checkin
            upstream.checkin_status = lambda *_a, **_k: {"ok": True, "today_checked_in": False}
            upstream.checkin = lambda *_a, **_k: {"ok": True, "checked": False}
            try:
                result = auto_checkin.run()
                check("unconfirmed is a failure", result.get("ok") is False and "未签" in str(result.get("error")), str(result))
                import daily_done

                check("no done mark written", daily_done.done_ids("checkin") == [])
            finally:
                auto_checkin.set_enabled(was_enabled)
                upstream.checkin_status = original_status
                upstream.checkin = original_checkin
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_auto_checkin_skips_enterprise_accounts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp), enterprise="ent-1")
            auto_checkin.set_enabled(True)
            result = auto_checkin.run(force=True)
            check("enterprise skipped", "企业" in str(result.get("skipped")), str(result))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


# ── credential-recovery：换账号 vs 重新登录 ──────────────────────────────────


def test_recovery_prefers_a_verified_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            original = upstream.checkin_status
            upstream.checkin_status = lambda cred=None, **_k: {"ok": True}
            credential_recovery.reset_cache()
            try:
                result = credential_recovery.recover("cn", "999999")
                check("switch suggested", (result.get("usable_account") or {}).get("account_id") == "10001", str(result))
                check("no relogin needed", result.get("relogin_required") is False)
                check("advice names the account", "10001" in credential_recovery.describe(result)
                      or "甲" in credential_recovery.describe(result), credential_recovery.describe(result))
            finally:
                upstream.checkin_status = original
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_recovery_says_relogin_when_alone() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            credential_recovery.reset_cache()
            result = credential_recovery.recover("cn", "10001")  # 唯一账号就是失败的那个
            check("no usable account", result.get("usable_account") is None, str(result))
            check("relogin required", result.get("relogin_required") is True)
            check("advice says login", "重新登录" in credential_recovery.describe(result))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_recovery_does_not_pretend_when_probes_fail() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            original = upstream.checkin_status
            upstream.checkin_status = lambda cred=None, **_k: {"ok": False}
            credential_recovery.reset_cache()
            try:
                result = credential_recovery.recover("cn", "other-id")
                check("no suggestion", result.get("usable_account") is None, str(result))
                check("not relogin either", result.get("relogin_required") is False, str(result))
                check("advice is honest", "探测也不通" in credential_recovery.describe(result), credential_recovery.describe(result))
            finally:
                upstream.checkin_status = original
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


# ── shim 的 tokens/s 解析（正则本身曾写坏过一次）────────────────────────────


def test_tps_regex_matches_the_usage_frame() -> None:
    import re

    pattern = '"completion_tokens"' + chr(92) + "s*:" + chr(92) + "s*(" + chr(92) + "d+)"
    frame = 'data: {"choices":[],"usage":{"completion_tokens": 42, "total_tokens": 60}}'
    check("parses completion_tokens", re.findall(pattern, frame) == ["42"], str(re.findall(pattern, frame)))
    check("no false positive", re.findall(pattern, "no usage here") == [])


def test_markup_diagnosis_counts_without_keeping_text() -> None:
    import dsml

    sample = ('<tool_calls><invoke name="bash"><parameter name="cmd">pwd</parameter>'
              "</invoke></tool_calls>")
    good = dsml.StreamRecoverer({"bash"})
    _text, calls = good.feed(sample)
    check("recovered counts as seen", good.markup_seen == 1 and bool(calls), f"{good.markup_seen} {bool(calls)}")

    bad = dsml.StreamRecoverer({"other"})
    emitted, calls2 = bad.feed(sample)
    check("rejection recorded", bad.rejections == ["undeclared:bash"], str(bad.rejections))
    check("text is not swallowed", "invoke" in emitted, emitted[:60])
    check("diagnosis holds no payload", "pwd" not in str(bad.rejections), str(bad.rejections))


# ── catalog 修复 / device 状态 / 逐包余额 ────────────────────────────────────


def test_catalog_repair_reports_drift_and_caches_it() -> None:
    import catalog

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            roster = [{"id": "m-new", "name": "New", "supportsImages": True},
                      {"id": "kimi-k3-1", "name": "Kimi", "supportsImages": True}]
            result = catalog.repair(roster)
            check("repair ok", result.get("ok") is True, str(result))
            check("total is the live roster", result.get("total") == 2, str(result.get("total")))
            check("cache written", (pathlib_path() / "catalog-live.json").is_file())
            check("added reported", "m-new" in (result.get("added") or []), str(result.get("added")))
            loaded = catalog.load(refresh=True)
            check("load sees the cache", "m-new" in loaded, str(list(loaded)[:4]))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_catalog_repair_refuses_an_empty_roster() -> None:
    import catalog

    check("empty roster refused", catalog.repair([]).get("ok") is False)


def test_device_state_explains_the_next_step() -> None:
    import device

    readout = device.state(None)
    check("tier reported", readout.get("tier") in {"token", "virtual", "none"}, str(readout.get("tier")))
    check("salt state reported", readout.get("salt", {}).get("state") is not None)
    check("action is present", bool(readout.get("action")), str(readout.get("action")))
    text = device.describe_state(readout)
    check("describe is one line", chr(10) not in text and "→" in text, text)
    check("no token bytes in the readout", "token" not in str(readout.get("headers")), str(readout.get("headers")))


def pathlib_path():
    from pathlib import Path

    return Path(os.environ["WORKBUDDY_STATE_DIR"])


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
