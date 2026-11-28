"""上游把调用写成正文这件事的诊断报告（对应上游 `markup-diagnosis.ts`）。

`dsml.py` 负责**修**（把 markup 恢复成 tool_calls），这里负责**说清它有多常发生、
为什么被拒**。分开的理由很实际：恢复逻辑必须快、必须静默；统计必须能贴进 issue。

## 只统计，不保存正文

报告里只有计数、比例、拒绝原因和模型 id。**任何一帧的文本内容都不进来**——
诊断报告最容易被随手贴到公开的地方。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def state_dir() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    return Path(root) if root else Path.home() / ".workbuddy2api"


def events_path() -> Path:
    return state_dir() / "shim-events.jsonl"


def _records(days: float) -> list[dict[str, Any]]:
    cutoff = time.time() - max(days, 0) * 86400
    rows: list[dict[str, Any]] = []
    try:
        text = events_path().read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        at = record.get("at")
        if isinstance(at, (int, float)) and at >= cutoff:
            rows.append(record)
    return rows


def report(days: float = 7.0) -> dict[str, Any]:
    """汇总窗口内的 markup 情况。"""
    rows = _records(days)
    seen = recovered = 0
    reasons: dict[str, int] = {}
    by_model: dict[str, int] = {}
    rejected_events = 0

    for record in rows:
        markup = record.get("markup")
        dsml = record.get("dsml")
        if isinstance(dsml, (int, float)) and dsml:
            recovered += int(dsml)
        if not isinstance(markup, dict):
            continue
        count = markup.get("seen")
        if isinstance(count, int) and count:
            seen += count
            model = str(record.get("model") or "?")
            by_model[model] = by_model.get(model, 0) + count
        rejected = markup.get("rejected")
        if isinstance(rejected, list) and rejected:
            rejected_events += 1
            for reason in rejected:
                key = str(reason).split(":")[0]
                reasons[key] = reasons.get(key, 0) + 1

    requests = len(rows)
    rate = (seen / requests * 100) if requests else 0.0
    if seen == 0:
        verdict = "窗口内没有出现 markup：上游这段缺陷没在这台机器上发生，恢复层是纯保险。"
    elif recovered >= seen:
        verdict = "出现的 markup 全部被恢复：客户端没看到裸标记。"
    elif recovered == 0:
        verdict = "出现了 markup 但一条都没恢复：检查拒绝原因（多半是名字未声明）。"
    else:
        verdict = f"部分恢复：{seen - recovered} 次被拒，见 reasons。"

    return {
        "ok": True,
        "window_days": days,
        "requests": requests,
        "markup_seen": seen,
        "markup_recovered": recovered,
        "markup_rejected_events": rejected_events,
        "rate_percent": round(rate, 2),
        "reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1])[:8]),
        "verdict": verdict,
    }


def describe(result: dict[str, Any]) -> str:
    return (f"markup：{result.get('markup_seen')} 次出现 / {result.get('markup_recovered')} 次恢复"
            f"（{result.get('requests')} 次请求，{result.get('rate_percent')}%）— {result.get('verdict')}")
