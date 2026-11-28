"""A render throw must not leave a blank panel.

Upstream wraps the card body in `CardBodyBoundary` so a render error shows its message
(issue #139). This runtime has no class boundaries, so the equivalent has to live in
`mount` — the one place every component goes through.

The failure this prevents is silent: `replaceChildren` was never reached, so the panel
was simply empty. Nothing errored in a way the user could see, and an empty card reads as
"the plugin is broken" without saying what broke.

Two behaviours, both asserted here:

* with no previous paint, the panel shows the error instead of nothing;
* with a previous paint on screen, that paint is KEPT and the notice is appended, so a
  transient render bug does not erase the last good screen.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "desktop" / "ui" / "react-lite.js"
PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


#: A minimal DOM: enough for the runtime's createElement/appendChild/replaceChildren, and
#: a textContent getter so the assertion reads what a user would see.
HARNESS = """
const { mount, h } = await import('file:///' + process.argv[2].replace(/\\\\/g, '/'));

class Node {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.childNodes = [];
    this.attributes = {};
    this._text = '';
  }
  setAttribute(key, value) {
    this.attributes[key] = value;
    if (key === 'class') this.className = value;
  }
  appendChild(child) { this.childNodes.push(child); return child; }
  replaceChildren(...children) { this.childNodes = children; }
  get firstChild() { return this.childNodes[0]; }
  removeChild(child) {
    this.childNodes = this.childNodes.filter((item) => item !== child);
  }
  set textContent(value) { this._text = value; }
  get textContent() {
    return this._text || this.childNodes.map((c) => c.textContent || '').join('');
  }
}

globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => {
    const node = new Node('#text');
    node._text = String(text);
    return node;
  },
  createDocumentFragment: () => new Node('#fragment'),
};

console.error = () => {};

// 1) A throw on the very first paint: the panel must show the error, not nothing.
const fresh = new Node('div');
mount(fresh, () => { throw new Error('first-paint-boom'); });
console.log(JSON.stringify({
  case: 'fresh',
  children: fresh.childNodes.length,
  text: fresh.textContent,
  className: fresh.childNodes[0] ? fresh.childNodes[0].className : '',
}));

// 2) A throw AFTER a good paint: keep the good screen and add a notice beside it.
const kept = new Node('div');
let explode = false;
// ONE mount, so lastGood persists across the repaint. Two mounts would build a fresh
// runtime state and the retention check would test nothing.
const repaint = mount(kept, () => {
  if (explode) throw new Error('second-paint-boom');
  return h('div', { className: 'good-screen' }, 'healthy content');
});
const beforeChildren = kept.childNodes.length;
explode = true;
repaint();
console.log(JSON.stringify({
  case: 'kept',
  before: beforeChildren,
  after: kept.childNodes.length,
  keptGood: kept.textContent.indexOf('healthy content') >= 0,
  notice: kept.textContent.indexOf('second-paint-boom') >= 0,
}));

// 3) A healthy mount must be unaffected: no notice, no extra nodes.
const healthy = new Node('div');
mount(healthy, () => h('div', { className: 'ok' }, 'all fine'));
console.log(JSON.stringify({
  case: 'healthy',
  children: healthy.childNodes.length,
  text: healthy.textContent,
}));
"""


def run_harness() -> list[dict]:
    workspace = Path(tempfile.mkdtemp(prefix="wb-boundary-"))
    runtime = workspace / "react-lite.js"
    runtime.write_text(RUNTIME.read_text(encoding="utf-8"), encoding="utf-8")
    script = workspace / "harness.mjs"
    script.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(script), str(runtime)],
        capture_output=True, text=True, timeout=120,
    )
    rows = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    if not rows:
        raise AssertionError(f"harness produced nothing: {(result.stderr or '')[-400:]}")
    return rows


def test_a_first_paint_throw_shows_the_error() -> None:
    rows = {row["case"]: row for row in run_harness()}
    fresh = rows["fresh"]
    check("the panel has a child", fresh["children"] == 1, str(fresh))
    check("the error message is visible", "first-paint-boom" in fresh["text"], fresh["text"])
    check("it is marked as a render error",
          fresh["className"] == "dsm-workbuddy-render-error", fresh["className"])
    check("the panel is not blank", bool(fresh["text"].strip()), repr(fresh["text"]))


def test_a_later_throw_keeps_the_good_screen() -> None:
    rows = {row["case"]: row for row in run_harness()}
    kept = rows["kept"]
    check("the previous paint is still there", kept["keptGood"] is True, str(kept))
    check("the notice was added", kept["notice"] is True, str(kept))
    check("it did not replace the screen", kept["after"] >= kept["before"], str(kept))


def test_a_healthy_paint_is_unaffected() -> None:
    rows = {row["case"]: row for row in run_harness()}
    healthy = rows["healthy"]
    check("one child", healthy["children"] == 1, str(healthy))
    check("no error notice", "dsm-workbuddy-render-error" not in healthy["text"] and "boom" not in healthy["text"], healthy["text"])
    check("content rendered", "all fine" in healthy["text"], healthy["text"])


def test_the_runtime_has_the_boundary() -> None:
    """Guards the source: a future refactor must not drop the catch."""
    source = RUNTIME.read_text(encoding="utf-8")
    check("mount catches", "} catch (error) {" in source, "no catch in mount")
    check("it reports by class", "dsm-workbuddy-render-error" in source, "no notice class")
    check("it keeps the good screen", "lastGood" in source, "no lastGood tracking")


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
