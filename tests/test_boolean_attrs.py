"""A boolean attribute must never be written with a string value.

**The defect, seen in the panel.** The pool's 更多设置 section contains a `<details>` holding the
account-ordering rules, collapsed by default (`open: orderRulesOpen`, initial `false`). In the app
it was always expanded, and clicking the summary closed it for a frame and then it sprang back —
the header looked like it could not be hidden.

`react-lite.applyProps` wrote every non-special prop straight through
`setAttribute(key, String(value))`. HTML boolean attributes are true by PRESENCE, so
`setAttribute('open', 'false')` OPENS the `<details>`: the panel mounted expanded. Worse, the
`onToggle` handler set state, the re-render ran `applyProps` again, and the same
`open="false"` was written back after the user collapsed it. The summary was never dead — it was
being un-collapsed by every repaint.

**Why the assertion is about the attribute, not the property.** The node here is a stub, so a
test that only checked `node.open` would pass even with the old code (it would just be `false`
while the attribute said `'false'`). The bug lived in the attribute, so that is what is read.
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


#: A DOM stub that records attributes. `removeAttribute` exists because the fix calls it; the
#: stub is what proves the attribute is GONE rather than merely set to a falsy string.
HARNESS = """
const { h, mount } = await import('file:///' + process.argv[2].replace(/\\\\\\\\/g, '/'));

class Node {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.childNodes = [];
    this.attributes = {};
    this._text = '';
    this.className = '';
  }
  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === 'class') this.className = value;
  }
  removeAttribute(key) { delete this.attributes[key]; }
  getAttribute(key) { return key in this.attributes ? this.attributes[key] : null; }
  hasAttribute(key) { return key in this.attributes; }
  appendChild(child) { this.childNodes.push(child); return child; }
  replaceChildren(...children) { this.childNodes = children; }
  get firstChild() { return this.childNodes[0]; }
  removeChild(child) { this.childNodes = this.childNodes.filter((c) => c !== child); }
  set textContent(value) { this._text = value; }
  get textContent() {
    return this._text || this.childNodes.map((c) => c.textContent || '').join('');
  }
}

globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => { const n = new Node('#text'); n._text = String(text); return n; },
  createDocumentFragment: () => new Node('#fragment'),
};

// Find the <details> in a rendered tree.
function find(node, tag) {
  if (!node) return null;
  if (String(node.tagName).toLowerCase() === tag) return node;
  for (const child of node.childNodes || []) {
    const hit = find(child, tag);
    if (hit) return hit;
  }
  return null;
}

function report(label, root, tag) {
  const el = find(root, tag);
  console.log(JSON.stringify({
    case: label,
    found: Boolean(el),
    attrs: el ? el.attributes : null,
    hasOpenAttr: el ? el.hasAttribute('open') : null,
    openProp: el ? el.open : null,
  }));
}

// 1) open={false} — the rules panel at rest. Must NOT carry the attribute at all.
const closed = new Node('div');
mount(closed, () => h('details', { open: false }, h('summary', null, 'rules')));
report('closed', closed, 'details');

// 2) open={true} — must carry it.
const opened = new Node('div');
mount(opened, () => h('details', { open: true }, h('summary', null, 'rules')));
report('opened', opened, 'details');

// 3) The repaint path: open, then collapse. This is what the user did by clicking the summary.
const toggled = new Node('div');
let isOpen = true;
const repaint = mount(toggled, () =>
  h('details', { open: isOpen }, h('summary', null, 'rules')));
report('toggled_open', toggled, 'details');
isOpen = false;
repaint();
report('toggled_closed', toggled, 'details');

// 4) Another boolean attribute on a plain element, to prove the rule is general.
const hidden = new Node('div');
mount(hidden, () => h('div', { hidden: false, className: 'keep' }, 'content'));
console.log(JSON.stringify({
  case: 'hidden_false',
  attrs: hidden.firstChild ? hidden.firstChild.attributes : null,
  hasHiddenAttr: hidden.firstChild ? hidden.firstChild.hasAttribute('hidden') : null,
}));

// 5) A non-boolean attribute must be unaffected by the fix.
const plain = new Node('div');
mount(plain, () => h('div', { title: 'hello', 'data-x': '1' }, 'body'));
console.log(JSON.stringify({
  case: 'plain',
  attrs: plain.firstChild ? plain.firstChild.attributes : null,
}));
"""


def run_harness() -> dict[str, dict]:
    workspace = Path(tempfile.mkdtemp(prefix="wb-boolattr-"))
    runtime = workspace / "react-lite.js"
    runtime.write_text(RUNTIME.read_text(encoding="utf-8"), encoding="utf-8")
    script = workspace / "harness.mjs"
    script.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        ["node", str(script), str(runtime)],
        capture_output=True, text=True, timeout=120,
    )
    rows: dict[str, dict] = {}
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
        raise AssertionError(f"harness produced nothing: {(result.stderr or '')[-400:]}")
    return rows


def test_open_false_carries_no_attribute() -> None:
    """The bug in one line: `open="false"` means open, so the attribute must be absent."""
    row = run_harness()["closed"]
    check("the details rendered", row["found"] is True, str(row))
    check("no open attribute at all", row["hasOpenAttr"] is False, str(row["attrs"]))
    check("the property is false", row["openProp"] is False, str(row))


def test_open_true_is_present() -> None:
    row = run_harness()["opened"]
    check("the attribute exists", row["hasOpenAttr"] is True, str(row["attrs"]))


def test_collapsing_survives_a_repaint() -> None:
    """Exactly the user's symptom: it opened, they clicked, it came back."""
    rows = run_harness()
    opened = rows["toggled_open"]
    closed = rows["toggled_closed"]
    check("it starts open", opened["hasOpenAttr"] is True, str(opened["attrs"]))
    check("the repaint closed it", closed["hasOpenAttr"] is False, str(closed["attrs"]))


def test_the_rule_is_general() -> None:
    """`hidden` was broken the same way; the fix must not be a special case for `open`."""
    row = run_harness()["hidden_false"]
    check("no hidden attribute", row["hasHiddenAttr"] is False, str(row["attrs"]))


def test_ordinary_attributes_still_work() -> None:
    row = run_harness()["plain"]
    attrs = row["attrs"] or {}
    check("title kept", attrs.get("title") == "hello", str(attrs))
    check("data- attribute kept", attrs.get("data-x") == "1", str(attrs))


def test_the_runtime_lists_boolean_attributes() -> None:
    """Guards the source so a refactor cannot quietly drop the set."""
    source = RUNTIME.read_text(encoding="utf-8")
    check("the set exists", "BOOLEAN_ATTRS" in source, "no boolean attribute set")
    check("open is in it", "'open'" in source, "open missing from the set")
    check("it removes the attribute", "removeAttribute" in source,
          "a false value must remove, not write 'false'")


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
