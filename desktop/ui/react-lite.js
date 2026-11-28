/**
 * A very small React-compatible runtime, because the Hermes desktop plugin half
 * has no react-dom.
 *
 * Why this exists: the upstream card (`WorkBuddyCard.tsx`, 4,680 lines) is written
 * in React — `h()` calls plus hooks. Re-transcribing it into imperative DOM code
 * by hand would drift within a week and would be thousands of lines of risk. This
 * runtime lets the ported components keep their shape (`h`, `useState`,
 * `useEffect`, `useRef`, `useCallback`, `useMemo`) and renders to real DOM.
 *
 * What it deliberately does NOT do: reconciliation by key, concurrent rendering,
 * context, portals. The card is a settings panel — it re-renders on state change
 * and that is enough. Re-render granularity is per mounted root, so keep the tree
 * shallow.
 *
 * Rules that keep it honest:
 * 1. Every render rebuilds the subtree; event handlers are re-bound. No stale DOM.
 * 2. Hooks are positional, exactly like React: same order every render, or it
 *    throws. A silent hook-order bug is worse than a crash.
 * 3. `useEffect` runs after paint (microtask), and its cleanup runs before the
 *    next run and on unmount.
 */

let current = null; // the instance being rendered
let hookIndex = 0;
let pendingEffects = [];

function scheduleEffect(effect) {
  pendingEffects.push(effect);
}

function flushEffects() {
  const queue = pendingEffects;
  pendingEffects = [];
  for (const run of queue) {
    try {
      run();
    } catch (error) {
      // An effect that throws must not take the panel down; the card still shows.
      console.error('[workbuddy] effect failed', error);
    }
  }
}

/** Create an element descriptor. Text and numbers are coerced to text nodes. */
export function h(type, props, ...children) {
  return { type, props: props || {}, children: normalizeChildren(children) };
}

export function Fragment(props) {
  return props?.children ?? null;
}

/**
 * Flatten whatever a descriptor carries as children into an array.
 *
 * `h` already hands over a flat array, but `jsx`/`jsxs` pass `props.children`
 * raw: a single child, an array, a nested array, or nothing at all. Rendering
 * needs one shape, and an absent child is an empty list rather than a crash.
 */
function normalizeChildren(value) {
  const flat = [];
  const push = (child) => {
    if (child === null || child === undefined || child === false || child === true) return;
    if (Array.isArray(child)) {
      child.forEach(push);
      return;
    }
    flat.push(child);
  };
  push(value);
  return flat;
}

function setStyle(node, style) {
  if (!style) return;
  if (typeof style === 'string') {
    node.setAttribute('style', style);
    return;
  }
  for (const [key, value] of Object.entries(style)) {
    if (value === null || value === undefined) continue;
    if (key.startsWith('--')) node.style.setProperty(key, String(value));
    else node.style[key] = value;
  }
}

const SVG_NS = 'http://www.w3.org/2000/svg';

// Tags that only exist in the SVG namespace. Creating any of these with
// `document.createElement` yields a `HTMLUnknownElement` — it serialises fine, so the DOM
// dump looks correct, but nothing paints and `getBBox()` throws. That is a silent failure
// worth costing a constant.
const SVG_TAGS = new Set([
  'svg', 'g', 'defs', 'symbol', 'use', 'marker', 'clipPath', 'mask', 'pattern',
  'linearGradient', 'radialGradient', 'text', 'textPath', 'tspan', 'image',
  'foreignObject', 'view',
]);
const SVG_CHILD_TAGS = new Set([
  'path', 'circle', 'ellipse', 'line', 'polygon', 'polyline', 'rect',
  'stop', 'animate', 'animateTransform', 'animateMotion', 'filter',
  'feBlend', 'feColorMatrix', 'feGaussianBlur', 'feOffset', 'feMerge', 'feMergeNode',
]);

// SVG attribute names are case-sensitive (`viewBox`, `shapeRendering`, `preserveAspectRatio`),
// and `setAttribute` on an SVG element keeps whatever case it is given — so passing `viewBox`
// through the generic path lands as `viewbox`, which SVG ignores. Re-apply the ones that
// matter with their canonical spelling.
const SVG_CASE_SENSITIVE = {
  viewbox: 'viewBox',
  shaperendering: 'shapeRendering',
  preserveaspectratio: 'preserveAspectRatio',
  gradientunits: 'gradientUnits',
  gradienttransform: 'gradientTransform',
  patternunits: 'patternUnits',
  markerwidth: 'markerWidth',
  markerheight: 'markerHeight',
  refx: 'refX',
  refy: 'refY',
  textlength: 'textLength',
  pathlength: 'pathLength',
};

// HTML boolean attributes — true by presence, so their VALUE must never be written as an
// attribute. `open` belongs to this family and used to be handled as a string, which made
// `<details open={false}>` render expanded (see the comment in `applyProps`).
const BOOLEAN_ATTRS = new Set([
  'open', 'hidden', 'multiple', 'required', 'autofocus', 'novalidate', 'inert',
  'reversed', 'readonly', 'disabled', 'checked', 'selected', 'loop', 'muted',
  'controls', 'autoplay', 'default', 'formnovalidate', 'itemscope', 'nomodule',
]);

function applyProps(node, props) {
  // A <select> cannot take its value before its <option>s exist: the browser
  // resets it to '' and then selects the FIRST option, so the picker displayed a
  // different choice than the state held on every first paint. Hand the value
  // back to the caller, which applies it once the children are in.
  let deferredValue;
  for (const [key, value] of Object.entries(props || {})) {
    if (key === 'children' || value === null || value === undefined) continue;
    if (key === 'style') {
      setStyle(node, value);
      continue;
    }
    if (key === 'className') {
      node.setAttribute('class', String(value));
      continue;
    }
    if (key === 'key' || key === 'ref') continue;
    if (key.startsWith('on') && typeof value === 'function') {
      const name = key.slice(2).toLowerCase();
      // React's `onChange` IS the `input` event. The DOM's `change` fires only on
      // blur, so a controlled text field stayed a keystroke behind: the draft was
      // not updated — and its 保存 button stayed disabled — until the user clicked
      // away. `select`/`checkbox`/`radio` keep `change`: they have no `input`
      // equivalent, and binding both would fire the same write twice.
      const type = String(props.type || node.type || 'text').toLowerCase();
      const textish = /^(input|textarea)$/i.test(String(node.tagName || ''))
        && !/^(checkbox|radio|file|range|color|submit|button|reset)$/.test(type);
      if (name === 'change' && textish) {
        node.addEventListener('input', value);
        continue;
      }
      node.addEventListener(name, value);
      continue;
    }
    if (key === 'value') {
      if (String(node.tagName || '').toUpperCase() === 'SELECT') {
        deferredValue = value;
        continue;
      }
      node[key] = value;
      continue;
    }
    if (key === 'checked') {
      node[key] = value;
      continue;
    }
    if (key === 'disabled' || key === 'selected' || key === 'readOnly') {
      node[key] = Boolean(value);
      if (value) node.setAttribute(key.toLowerCase(), '');
      continue;
    }
    // HTML boolean attributes are true by PRESENCE, not by value: `setAttribute('open', 'false')`
    // opens the element. Falling through to the generic branch below did exactly that to
    // `<details open={false}>`, so the rules panel rendered expanded, and every re-render wrote
    // `open="false"` back after the user collapsed it — the summary looked completely dead.
    // Reflect the property instead, which is the only thing the browser reads back.
    if (BOOLEAN_ATTRS.has(key)) {
      node[key] = Boolean(value);
      if (value) node.setAttribute(key.toLowerCase(), '');
      else node.removeAttribute(key.toLowerCase());
      continue;
    }
    if (key.startsWith('aria-') || key.startsWith('data-')) {
      node.setAttribute(key, String(value));
      continue;
    }
    if (value === true) {
      node.setAttribute(key, '');
      continue;
    }
    node.setAttribute(SVG_CASE_SENSITIVE[key.toLowerCase()] || key, String(value));
  }
  return deferredValue;
}

function renderChild(child) {
  if (child === null || child === undefined || child === false || child === true) {
    return document.createTextNode('');
  }
  if (typeof child === 'string' || typeof child === 'number') {
    return document.createTextNode(String(child));
  }
  if (Array.isArray(child)) {
    const fragment = document.createDocumentFragment();
    child.forEach((item) => fragment.appendChild(renderChild(item)));
    return fragment;
  }
  const { type, props } = child;
  // Two descriptor shapes reach this function. `h(type, props, ...kids)` from the
  // WorkBuddy card keeps kids in `descriptor.children`; `jsx`/`jsxs` from
  // `react/jsx-runtime` (what the ported upstream components use) keeps them in
  // `props.children` and has no `children` key at all. Reading only the former
  // crashed the whole panel with "Cannot read properties of undefined (reading
  // 'forEach')" as soon as any ported component rendered.
  const children = normalizeChildren(
    child.children !== undefined ? child.children : props && props.children,
  );
  if (typeof type === 'function') {
    // A component. Hook state is keyed by the component TYPE plus how many times
    // that type has already rendered in this paint — NOT by a running counter over
    // the whole tree. A global counter shifted every component below any
    // conditional node, so `MediaPanel` could inherit another component's hook
    // slots and read a string state as an object; the live log showed
    // "prompt.trim is not a function" from exactly that.
    const counts = current.typeCounts;
    const seen = counts.get(type) || 0;
    counts.set(type, seen + 1);
    const instanceId = `${type.name || 'anon'}#${seen}`;
    const saved = { current, hookIndex };
    current = { ...saved.current, instanceId };
    hookIndex = 0;
    let output;
    try {
      output = type({ ...props, children });
    } finally {
      current = saved.current;
      hookIndex = saved.hookIndex;
    }
    return renderChild(output);
  }
  // SVG tags must be created in the SVG namespace. `document.createElement('svg')` produces
  // an HTMLUnknownElement: the markup looks right in outerHTML but nothing paints, because the
  // HTML parser never gives it SVG layout. createElementNS is also what makes `path`, `circle`
  // and friends actually draw.
  const tag = String(type || 'div');
  const node = (SVG_TAGS.has(tag) || SVG_CHILD_TAGS.has(tag))
    ? document.createElementNS(SVG_NS, tag)
    : document.createElement(tag);
  const deferredValue = applyProps(node, props);
  children.forEach((item) => node.appendChild(renderChild(item)));
  // Only now can a <select> hold a value: with no matching <option> yet, the
  // assignment was discarded and the picker fell back to its first entry.
  if (deferredValue !== undefined && deferredValue !== null) node.value = deferredValue;
  return node;
}

function hookSlot(initial) {
  if (!current) throw new Error('hooks can only be called while rendering');
  let instance = current.instances.get(current.instanceId);
  if (!instance) {
    instance = { hooks: [] };
    current.instances.set(current.instanceId, instance);
  }
  const index = hookIndex++;
  if (index >= instance.hooks.length) {
    instance.hooks[index] = { value: initial, deps: undefined, cleanup: null };
  }
  return instance.hooks[index];
}

/**
 * Re-render everything under a root. The card is small enough for this.
 *
 * A throw anywhere in the tree used to leave the panel blank: `replaceChildren` was
 * never reached, so the user saw an empty card with no explanation — the failure mode
 * upstream fixed with `CardBodyBoundary` (issue #139). Catching here is the only place
 * that covers every component, since this runtime has no class-based boundaries.
 *
 * The fallback names the error and keeps the previous paint's DOM in place when there is
 * one, so a transient render bug does not erase the last good screen.
 */
export function mount(root, render) {
  const instances = new Map();
  const cleanups = [];
  let painting = false;
  // A setter called while a paint is in flight (which is every effect: the card
  // syncs drafts with `useEffect(() => setX(prop), [prop])`) used to be dropped
  // by the `painting` guard, so the value landed in state and the screen kept the
  // old one until an unrelated click repainted. Measured before the fix: `v=init`
  // after mount, `v=X` only after the next external paint. Request a repaint
  // instead of dropping it, and run it after `painting` clears so a chain of
  // effects cannot recurse.
  let repaintRequested = false;
  let repaints = 0;
  let lastGood = null;
  const paint = () => {
    if (painting) { repaintRequested = true; return; }
    painting = true;
    try {
      current = { instances, counter: 0, typeCounts: new Map(), paint };
      hookIndex = 0;
      const tree = renderChild(render());
      current = null;
      root.replaceChildren(tree);
      lastGood = tree;
      flushEffects();
      // Remember effect cleanups so unmount can stop timers.
      for (const instance of instances.values()) {
        for (const hook of instance.hooks) {
          if (typeof hook.cleanup === 'function' && !cleanups.includes(hook)) cleanups.push(hook);
        }
      }
    } catch (error) {
      // Everything the failure needs, and nothing that could itself throw.
      current = null;
      try {
        const notice = document.createElement('div');
        notice.setAttribute('class', 'dsm-workbuddy-render-error');
        const detail = error && error.message ? error.message : String(error);
        // ASCII on purpose: this string travels through consoles and editors that do
        // not all agree on an encoding, and a corrupted diagnostic is worse than a terse
        // one. It has already been through one encoding accident.
        notice.textContent = `WorkBuddy panel render error: ${detail}`;
        notice.setAttribute('data-wb-render-error', '1');
        if (lastGood && root.childNodes && root.childNodes.length) {
          // Keep what is on screen and report beside it, rather than blanking it.
          root.appendChild(notice);
        } else {
          root.replaceChildren(notice);
        }
      } catch {
        // Reporting must never throw; a blank panel is the worst acceptable outcome.
      }
      if (typeof console !== 'undefined' && console.error) {
        console.error('workbuddy card render failed', error);
      }
    } finally {
      painting = false;
      current = null;
      // One repaint per settled paint, never a loop: the re-run either settles or
      // requests another. Bounded so a component that sets state unconditionally
      // in an effect degrades to "one extra frame", not a hung panel — and the
      // budget RESETS as soon as a paint settles quietly, so an ordinary
      // effect-driven repaint is never counted against a later one.
      if (repaintRequested) {
        repaintRequested = false;
        if (repaints < 10) {
          repaints += 1;
          paint();
        } else {
          repaints = 0;
        }
      } else {
        repaints = 0;
      }
    }
  };
  paint();
  paint.unmount = () => {
    for (const hook of cleanups) {
      try {
        if (typeof hook.cleanup === 'function') hook.cleanup();
      } catch (error) {
        console.error('[workbuddy] unmount cleanup failed', error);
      }
      hook.cleanup = null;
    }
    root.replaceChildren();
  };
  return paint;
}

export function useState(initial) {
  const slot = hookSlot(initial);
  const paint = current.paint;
  if (!slot.setter) {
    slot.setter = (next) => {
      const value = typeof next === 'function' ? next(slot.value) : next;
      if (Object.is(value, slot.value)) return;
      slot.value = value;
      paint();
    };
  }
  return [slot.value, slot.setter];
}

export function useRef(initial) {
  const slot = hookSlot(undefined);
  if (slot.value === undefined) slot.value = { current: initial };
  return slot.value;
}

export function useMemo(factory, deps) {
  const slot = hookSlot(undefined);
  const changed = !slot.deps || !deps || deps.length !== slot.deps.length
    || deps.some((dep, index) => !Object.is(dep, slot.deps[index]));
  if (changed) {
    slot.value = factory();
    slot.deps = deps;
  }
  return slot.value;
}

export function useCallback(fn, deps) {
  return useMemo(() => fn, deps);
}

export function useEffect(effect, deps) {
  const slot = hookSlot(undefined);
  const changed = !slot.deps || !deps || deps.length !== slot.deps.length
    || deps.some((dep, index) => !Object.is(dep, slot.deps[index]));
  if (!changed) return;
  slot.deps = deps;
  scheduleEffect(() => {
    if (typeof slot.cleanup === 'function') {
      try {
        slot.cleanup();
      } catch (error) {
        console.error('[workbuddy] effect cleanup failed', error);
      }
    }
    const cleanup = effect();
    slot.cleanup = typeof cleanup === 'function' ? cleanup : null;
  });
}
