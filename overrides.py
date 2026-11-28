"""Per-model capability overrides (the "image toggle" of the WorkBuddy UI).

The bridge reports what each model *can* do; users still want to *turn things off*
per model — most often vision, so an image-heavy prompt never lands on a model
that bills for it. Overrides live in ``overrides.json`` next to the provider
plugin, because that is the process that consumes them::

    {"deepseek-v4-flash": {"supports_vision": false},
     "kimi-k3-1": {"context_window": 200000}}

Every function takes an explicit path, so the plugin (writer) and the provider
(reader) can share this module without guessing where the file lives.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_ALLOWED = {"supports_vision", "supports_reasoning", "context_window", "max_tokens", "enabled"}


def load(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(model): {k: v for k, v in opts.items() if k in _ALLOWED}
        for model, opts in raw.items() if isinstance(opts, dict)
    }


def save(path: Path, data: dict[str, dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_json(target, data)


def set_option(path: Path, model: str, key: str, value: Any) -> dict[str, dict[str, Any]]:
    """Set (or clear, with ``None``) one override and persist it."""
    if key not in _ALLOWED:
        raise ValueError(f"不支持的覆盖项：{key}（可选 {', '.join(sorted(_ALLOWED))}）")
    data = load(path)
    entry = dict(data.get(model) or {})
    if value is None:
        entry.pop(key, None)
    else:
        entry[key] = value
    if entry:
        data[model] = entry
    else:
        data.pop(model, None)
    save(path, data)
    return data




def _write_json(target, data):
    """Atomic JSON write; see state_files for why it matters."""
    import state_files

    state_files.write_json(target, data, indent=1, sort_keys=True)

def apply(caps: dict[str, dict[str, Any]], data: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return ``caps`` with overrides folded in (unknown models are ignored)."""
    if not data:
        return caps
    merged = {model: dict(values) for model, values in caps.items()}
    for model, options in data.items():
        if model in merged:
            merged[model].update(options)
    return merged