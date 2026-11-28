"""The status-bar popover must read like DSH's credits table, not a second dashboard.

This is the regression that keeps happening: the popover is rebuilt from the pane's
parts, so it silently grows a service block, a settings block and an action footer.
Assert the *shape* — title, two columns, one row per account, the read clock — and
that the pane-only blocks stay out.
"""
from __future__ import annotations

import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "desktop" / "plugin.js"
PASSED: list[str] = []


def check(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(label)
    PASSED.append(label)


def _chip_block() -> str:
    text = PLUGIN.read_text(encoding="utf-8")
    start = text.index("function Chip({ ctx }) {")
    end = text.index("// ── pane ──", start)
    return text[start:end]


def test_chip_block_exists() -> None:
    check("the status-bar chip renders a chip", "hwb-chip" in _chip_block())


def test_popover_titles_the_credits_table() -> None:
    check("the popover titles itself", "t('creditsTitle')" in _chip_block())


def test_popover_offers_refresh_and_settings() -> None:
    block = _chip_block()
    check("the popover can refresh", "t('refresh')" in block)
    check("the popover has a settings door", "t('settingsBtn')" in block)


def test_popover_is_the_account_table() -> None:
    check("the popover is the account table", "AccountRows" in _chip_block())


def test_popover_carries_no_service_or_settings_blocks() -> None:
    """把「一眼看余额」变成仪表盘的那两块。"""
    block = _chip_block()
    check("no service credits block", "CreditsLine" not in block)
    check("no settings block", "SettingRows" not in block)
    check("no backend label", "backendLabel" not in block)


def test_popover_carries_no_action_footer() -> None:
    """签到 / 重启 属于 pane；弹层到底部读取时间为止。"""
    block = _chip_block()
    # `hwb-foot-spacer` is the flex push in the title row, not the footer itself.
    check("no action footer", "className: 'hwb-foot'" not in block)
    check("no check-in button", "actions.checkin.mutate" not in block)
    check("no restart button", "bridgeAction.mutate" not in block)


def test_popover_ends_with_the_read_clock() -> None:
    block = _chip_block()
    check("the popover carries a stamp", "hwb-stamp" in block)
    check("the stamp is tied to the fetch time", "stampOf(credits.dataUpdatedAt)" in block)


def test_popover_does_not_hide_the_balance_when_stopped() -> None:
    """服务停了也还有余额可看——那正是最想知道的时刻。"""
    block = _chip_block()
    rows = [ln for ln in block.splitlines() if "AccountRows" in ln]
    check("the table is rendered", bool(rows))
    check("the table is not gated on the service running", "bridge.running" not in rows[0])


def test_the_table_is_not_passed_as_a_key() -> None:
    """`jsx(type, props, key)` — a third positional arg is the KEY, not children.

    Passing the table body there renders an empty `<table>`: no header, no rows,
    no error. That is how the popover came up with only「添加账号」in it.
    """
    text = PLUGIN.read_text(encoding="utf-8")
    # Real bug shape: `jsx('table', { …props… }, <element>)` — the third
    # positional argument is the key, so the element there never renders.
    # `jsx('option', { value, children }, key)` is fine: props carry children.
    offenders = []
    for n, line in enumerate(text.splitlines(), 1):
        m = re.search(r"\bjsxs?\((?:'[a-z]+'|[A-Z]\w*),\s*\{", line)
        if not m:
            continue
        depth, i = 0, m.end() - 1
        for i in range(m.end() - 1, len(line)):
            if line[i] == "{":
                depth += 1
            elif line[i] == "}":
                depth -= 1
                if depth == 0:
                    break
        props = line[m.end() - 1:i + 1]
        tail = line[i + 1:i + 40].lstrip()
        if "children" not in props and re.match(r",\s*[A-Za-z_$]", tail):
            offenders.append(f"{n}: {line.strip()[:110]}")
    check("no element passes children in the key slot", not offenders)
    for line in offenders:
        print(f"    offender {line}")


def test_three_locales_name_the_title() -> None:
    text = PLUGIN.read_text(encoding="utf-8")
    check("creditsTitle in all three locales", text.count("creditsTitle:") == 3)
    check("settingsBtn in all three locales", text.count("settingsBtn:") == 3)
    check("refreshing in all three locales", text.count("refreshing:") == 3)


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
