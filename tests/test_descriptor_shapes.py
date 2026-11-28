"""Both descriptor shapes must render, and hook state must follow the component.

Two production bugs shared one root: the renderer assumed a single shape for the
tree it walked.

1. `h(type, props, ...kids)` — the WorkBuddy card's own builder — keeps children in
   `descriptor.children`. `jsx`/`jsxs` from `react/jsx-runtime` — what every ported
   upstream component uses — keeps them in `props.children` and has NO `children`
   key. `renderChild` read only the first, so the first ported component to render
   threw "Cannot read properties of undefined (reading 'forEach')". The live log
   carried that message 1,659 times across three days, on every panel that mounted
   a ported component.

2. Hook slots were keyed by a running counter over the whole tree. Any conditional
   node shifted every component below it onto its neighbour's slots, so a component
   could read a string where it had stored an object. That is how
   "prompt.trim is not a function" reached the log: `MediaPanel` inherited someone
   else's state.

Both are silent in a source diff and both blank the panel, so each gets a case that
renders the real runtime and reads the DOM.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "desktop" / "ui" / "react-lite.js"
PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


HARNESS = r"""
const { mount, h, useState } = await import('file:///' + process.argv[2].replace(/\\/g, '/'));

class Node {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.children = [];
    this.attributes = {};
    this.style = {};
    this._text = null;
  }
  setAttribute(key, value) {
    this.attributes[key] = value;
    if (key === 'class') this.className = value;
  }
  appendChild(child) {
    if (child && child.__fragment) {
      for (const inner of child.children) this.appendChild(inner);
      return child;
    }
    this.children.push(child);
    return child;
  }
  addEventListener() {}
  replaceChildren(...nodes) { this.children = nodes; }
  get textContent() {
    if (this._text !== null) return this._text;
    return this.children.map((c) => c.textContent || '').join('');
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  *walk() { yield this; for (const c of this.children) yield* c.walk(); }
  byClass(name) {
    return [...this.walk()].filter((n) => (n.className || '').split(/\s+/).includes(name));
  }
}

globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => { const n = new Node('#text'); n._text = String(text); return n; },
  createDocumentFragment: () => { const n = new Node('#fragment'); n.__fragment = true; return n; },
};

const errors = [];
const realError = console.error;
console.error = (...args) => { errors.push(String(args[0])); };

// ── 1. props.children: the jsx/jsxs shape ────────────────────────────────────
const jsxRoot = new Node('div');
mount(jsxRoot, () => ({
  type: 'div',
  props: {
    className: 'root',
    children: [
      { type: 'span', props: { className: 'plain', children: 'text-from-props' } },
      // No children key at all — the shape that used to throw.
      { type: 'div', props: { className: 'empty' } },
      // A nested array of children.
      { type: 'div', props: { className: 'nested', children: ['a', ['b', 'c']] } },
      // A component receiving its children through props.
      { type: 'Wrap', props: { className: 'wrapped', children: 'inside-wrap' } },
    ],
  },
}));
const Wrap = ({ className, children }) => h('div', { className }, children);
console.log(JSON.stringify({
  case: 'jsx-shape',
  plain: (jsxRoot.byClass('plain')[0] || {}).textContent,
  empty: jsxRoot.byClass('empty').length,
  nested: (jsxRoot.byClass('nested')[0] || {}).textContent,
  wrapped: (jsxRoot.byClass('wrapped')[0] || {}).textContent,
  errors: errors.length,
}));

// ── 2. h() shape must keep working exactly as before ─────────────────────────
const hRoot = new Node('div');
mount(hRoot, () => h('div', { className: 'hroot' },
  h('span', { className: 'hplain' }, 'text-from-h'),
  h('span', { className: 'hnested' }, ['x', ['y']]),
));
console.log(JSON.stringify({
  case: 'h-shape',
  plain: (hRoot.byClass('hplain')[0] || {}).textContent,
  nested: (hRoot.byClass('hnested')[0] || {}).textContent,
}));

// ── 3. hook identity must follow the component, not the position ─────────────
// `A` stores an object; `B` stores a string. A conditional node sits between them
// in one paint and not the other, which is what shifted the counter in production.
const shared = { count: 0 };
function A() {
  const [value] = useState({ kind: 'object' });
  return h('span', { className: 'a-value' }, typeof value);
}
function B() {
  const [text] = useState('string');
  return h('span', { className: 'b-value' }, typeof text);
}
function Tree({ withGate }) {
  return h('div', null,
    withGate ? h('span', { className: 'gate' }, 'gate') : null,
    h(A, null),
    h(B, null),
  );
}
const hookRoot = new Node('div');
let gate = true;
const repaint = mount(hookRoot, () => h(Tree, { withGate: gate }));
const beforeA = (hookRoot.byClass('a-value')[0] || {}).textContent;
const beforeB = (hookRoot.byClass('b-value')[0] || {}).textContent;
gate = false;
repaint();
const afterA = (hookRoot.byClass('a-value')[0] || {}).textContent;
const afterB = (hookRoot.byClass('b-value')[0] || {}).textContent;
console.log(JSON.stringify({
  case: 'hook-identity', beforeA, beforeB, afterA, afterB,
}));

// ── 4. the same component twice in one paint keeps two states ────────────────
function Slot({ seed }) {
  const [value] = useState(seed);
  return h('span', { className: 'slot' }, String(value));
}
const twinRoot = new Node('div');
mount(twinRoot, () => h('div', null, h(Slot, { seed: 'first' }), h(Slot, { seed: 'second' })));
console.log(JSON.stringify({
  case: 'twin-slots',
  values: twinRoot.byClass('slot').map((n) => n.textContent),
}));

console.error = realError;
"""


def run_harness() -> dict:
    workspace = Path(tempfile.mkdtemp(prefix="wb-shapes-"))
    runtime = workspace / "react-lite.js"
    runtime.write_text(RUNTIME.read_text(encoding="utf-8"), encoding="utf-8")
    script = workspace / "harness.mjs"
    script.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(script), str(runtime)],
        capture_output=True, text=True, timeout=120,
    )
    rows = {}
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        rows[row["case"]] = row
    if not rows:
        raise AssertionError(f"harness produced nothing: {(result.stderr or '')[-500:]}")
    return rows


def test_props_children_render() -> None:
    row = run_harness()["jsx-shape"]
    check("props.children text reaches the DOM",
          row["plain"] == "text-from-props", str(row))
    check("a descriptor with no children renders an empty node",
          row["empty"] == 1, str(row))
    check("a nested props.children array is flattened",
          row["nested"] == "abc", str(row))
    check("a component receives props.children",
          row["wrapped"] == "inside-wrap", str(row))
    check("nothing threw while rendering", row["errors"] == 0, str(row))


def test_h_shape_still_renders() -> None:
    row = run_harness()["h-shape"]
    check("h() text still reaches the DOM", row["plain"] == "text-from-h", str(row))
    check("h() nested arrays still flatten", row["nested"] == "xy", str(row))


def test_hook_state_follows_the_component() -> None:
    row = run_harness()["hook-identity"]
    check("the object component holds an object", row["beforeA"] == "object", str(row))
    check("the string component holds a string", row["beforeB"] == "string", str(row))
    check("removing a sibling does not move the object component",
          row["afterA"] == "object", str(row))
    check("removing a sibling does not move the string component",
          row["afterB"] == "string", str(row))


def test_two_instances_of_one_component_keep_two_states() -> None:
    row = run_harness()["twin-slots"]
    check("each instance keeps its own seed",
          row["values"] == ["first", "second"], str(row))


def test_the_runtime_keys_slots_by_type() -> None:
    """Guards the source: a future refactor must not go back to a global counter."""
    source = RUNTIME.read_text(encoding="utf-8")
    check("slots are keyed by type", "typeCounts" in source, "no typeCounts map")
    check("the global counter is gone",
          "current.counter++" not in source, "instanceId is a tree-wide counter again")
    check("children are normalised",
          "normalizeChildren" in source, "no normalizeChildren helper")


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
