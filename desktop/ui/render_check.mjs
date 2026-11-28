/**
 * Render the real card into a minimal DOM and assert what actually landed.
 *
 * Why this exists: `test_card_contract.py` proves the *backend* sends the fields,
 * and `test_new_controls_are_actually_rendered` proves a label string exists in
 * the source — but neither proves a control reached the DOM. Two features were
 * declared "done" while absent from the tree, so this renders the component and
 * walks the produced nodes.
 *
 * No jsdom: `react-lite` only needs createElement / createTextNode /
 * createDocumentFragment / appendChild, so a 40-line stub keeps the dependency
 * count at zero and makes the assertions boringly readable.
 *
 * Run: node desktop/ui/render_check.mjs
 */

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Find the checkbox that belongs to a control whose row text contains `label`.
// Counting checkboxes or indexing into the list breaks the moment a switch is added; identifying
// by label survives that and names the missing control when it fails.
function boxForLabel(root, label) {
  const rows = root.findAll((n) => n.tagName === 'LABEL' || n.tagName === 'LI');
  for (const row of rows) {
    if ((row.textContent || '').indexOf(label) < 0) continue;
    const box = row.findAll((n) => n.attributes && n.attributes.type === 'checkbox')[0];
    if (box) return box;
  }
  return null;
}

const HERE = dirname(fileURLToPath(import.meta.url));

// ── a DOM just large enough for react-lite ─────────────────────────────────
class Node {
  constructor(tag) {
    this.tagName = String(tag || '').toUpperCase();
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.style = {};
    this.parentNode = null;
    this._text = null;
    this.className = '';
  }
  get nodeType() { return 1; }
  appendChild(child) {
    if (child && child.__fragment) {
      for (const inner of child.children) this.appendChild(inner);
      child.children = [];
      return child;
    }
    if (child) {
      child.parentNode = this;
      this.children.push(child);
    }
    return child;
  }
  // react-lite writes classes with setAttribute('class', ...), so keep
  // `className` in sync or every class-based assertion reads empty.
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'class') this.className = String(value);
  }
  removeAttribute(name) {
    delete this.attributes[name];
    if (name === 'class') this.className = '';
  }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  removeEventListener(type) { delete this.listeners[type]; }
  // react-lite swaps a subtree with replaceChildren on every render.
  replaceChildren(...nodes) {
    this.children = [];
    for (const node of nodes) this.appendChild(node);
  }
  get firstChild() { return this.children[0] || null; }
  removeChild(child) {
    this.children = this.children.filter((node) => node !== child);
    if (child) child.parentNode = null;
    return child;
  }
  get textContent() {
    if (this._text !== null) return this._text;
    return this.children.map((child) => child.textContent).join('');
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  // Depth-first walk, used by the assertions below.
  *walk() {
    yield this;
    for (const child of this.children) yield* child.walk();
  }
  findAll(predicate) { return [...this.walk()].filter(predicate); }
  byClass(name) {
    return [...this.walk()].filter(
      (node) => (node.className || '').split(/\s+/).includes(name));
  }
}

class Text extends Node {
  constructor(value) { super('#text'); this._text = String(value); }
  get nodeType() { return 3; }
}

// `value` on <select>/<option> is not a plain property: the browser derives a
// select's value from the OPTION that carries `selected`, and assigning a value
// with no matching option is DISCARDED. A stub that just stored the assignment
// would have hidden the very bug the card hit — the saved model looked unset on
// first paint — so these two classes model the real rule.
class Option extends Node {
  constructor() { super('option'); this._selected = false; }
  set value(next) { this.attributes.value = String(next); }
  get value() { return this.attributes.value === undefined ? '' : this.attributes.value; }
  get selected() { return this._selected; }
  set selected(next) {
    this._selected = Boolean(next);
    if (this._selected && this.parentNode && this.parentNode.tagName === 'SELECT') {
      this.parentNode._select(this);
    }
  }
}

class Select extends Node {
  constructor() { super('select'); this._chosen = null; }
  appendChild(child) {
    const added = super.appendChild(child);
    // Adding options changes which one is selected, exactly as in a browser: the
    // first option wins when nothing has been chosen yet.
    if (child && String(child.tagName) === 'OPTION') this._refresh();
    return added;
  }
  _select(option) { this._chosen = option; }
  _refresh() {
    const options = this.children.filter((child) => String(child.tagName) === 'OPTION');
    if (!options.length) { this._chosen = null; return; }
    if (this._chosen && options.includes(this._chosen)) return;
    this._chosen = options.find((option) => option.selected) || options[0];
  }
  set value(next) {
    const wanted = String(next);
    const options = this.children.filter((child) => String(child.tagName) === 'OPTION');
    const match = options.find((option) => String(option.attributes.value) === wanted);
    // No matching option yet: the assignment is dropped. This is the behaviour that
    // made the saved model read as unset before the value was applied after children.
    if (!match) return;
    this._chosen = match;
  }
  get value() {
    if (this._chosen) return String(this._chosen.attributes.value === undefined ? '' : this._chosen.attributes.value);
    const options = this.children.filter((child) => String(child.tagName) === 'OPTION');
    return options.length ? String(options[0].attributes.value || '') : '';
  }
}

globalThis.document = {
  createElement: (tag) => {
    const name = String(tag).toLowerCase();
    if (name === 'select') return new Select();
    if (name === 'option') return new Option();
    return new Node(tag);
  },
  // `react-lite` builds SVG tags in the SVG namespace, because an HTML `createElement('svg')`
  // is an HTMLUnknownElement that never paints. The fake DOM has no namespace concept, so it
  // returns the same `Node` — the assertions here read structure and text, not pixels, and a
  // missing method here aborted the whole panel render rather than one decorative branch.
  createElementNS: (namespace, tag) => new Node(tag),
  createTextNode: (value) => new Text(value),
  createDocumentFragment: () => {
    const fragment = new Node('#fragment');
    fragment.__fragment = true;
    return fragment;
  },
};

// ── load the card's modules ─────────────────────────────────────────────────
// Copy card.js next to a copy of react-lite.js in a temp dir, so its
// `import ... from './react-lite.js'` resolves natively. Patching the source
// text was brittle (a regex ate the exports and the module failed to parse).
// The upstream copy is NOT loaded globally: doing so replaces the card's own wording
// with upstream's everywhere, and four assertions above pin our own copy. Instead it
// is loaded here and installed only around the block that needs it, then removed, so
// the rest of the harness keeps seeing our strings. In the packaged build
// `sync_plugin.py` inlines `upstream-locales.js` into the same IIFE, so `UPSTREAM_ZH`
// is a plain constant in scope — this is what reproduces that.
const { mkdtempSync, copyFileSync, rmSync } = await import('node:fs');
const { tmpdir } = await import('node:os');
const stage = mkdtempSync(resolve(tmpdir(), 'wb-card-'));
// Every run used to leave this directory behind: a full checkout of three modules
// per invocation, and nothing ever removed them.
process.on('exit', () => {
  try { rmSync(stage, { recursive: true, force: true }); } catch { /* best effort */ }
});
// The upstream copy travels with the card: in the packaged build `sync_plugin.py`
// inlines `upstream-locales.js` into the same IIFE, so `UPSTREAM_ZH` is in scope. The
// harness used to omit it, which meant no assertion here could see any string that
// comes from upstream — the whole `UPSTREAM_FOR` overlay was untested.
copyFileSync(resolve(HERE, 'upstream-locales.js'), resolve(stage, 'upstream-locales.js'));
const locales = await import(pathToFileURL(resolve(stage, 'upstream-locales.js')).href);
// Installed only around the upstream-copy block at the end of this file.
const withUpstreamLocales = async (run) => {
  globalThis.UPSTREAM_ZH = locales.UPSTREAM_ZH;
  globalThis.UPSTREAM_EN = locales.UPSTREAM_EN;
  try {
    return await run();
  } finally {
    delete globalThis.UPSTREAM_ZH;
    delete globalThis.UPSTREAM_EN;
  }
};
copyFileSync(resolve(HERE, 'react-lite.js'), resolve(stage, 'react-lite.js'));
// qr.js is imported by card.js, so it has to travel with it into the staging dir.
copyFileSync(resolve(HERE, 'qr.js'), resolve(stage, 'qr.js'));
copyFileSync(resolve(HERE, 'card.js'), resolve(stage, 'card.js'));
const card = await import(pathToFileURL(resolve(stage, 'card.js')).href);

// ── a ctx whose rest() answers from a fixture, so the render is deterministic ─
function fixtureCtx(status) {
  return {
    rest: async (path) => {
      if (path === '/status') return status;
      if (path.startsWith('/busy')) {
        // Shaped exactly like the CN gateway's answer, which is the only shape the
        // card is asked to read: `{data: [{model, busy_level}]}`.
        return {
          ok: true,
          data: [
            { model: 'deepseek-v4-flash', busy_level: 'idle' },
            { model: 'glm-5.3', busy_level: 'busy' },
            { model: 'hy3', busy_level: 'congested' },
          ],
        };
      }
      if (path === '/regions') {
        return {
          ok: true,
          regions: [
            { id: 'cn', label: 'CN', accounts: 4, enabled: true, locked: true },
            { id: 'global', label: 'Global', accounts: 0, enabled: false, locked: false },
          ],
        };
      }
      return { ok: true };
    },
  };
}

const STATUS = {
  ok: true,
  accounts: [
    { id: 'a1', nickname: 'TestAccount', backend: 'domestic', active: true },
    { id: 'a2', nickname: 'Wei', backend: 'domestic', active: false },
  ],
  web: {
    account: {},
    pool: {
      memberAccountIds: ['a1', 'a2'],
      effectiveMemberAccountIds: ['a1', 'a2'],
      targetModelId: 'deepseek-v4-flash',
      hiddenAccounts: [],
      checkinSupported: true,
    },
    poolAccounts: [
      { id: 'a1', excludedBy: null },
      { id: 'a2', excludedBy: null },
    ],
    checkin: { todayCheckedIn: true, streakDays: 33, nextStreakDay: 60, claimButtonText: '签到' },
    credits: { totalRemaining: 1000, packages: [] },
    // Deliberately uneven, so a share bar has something to say.
    accountCredits: [
      { id: 'a1', liveRemaining: 750, expiringSoon: 0, nearestExpiryMs: null, excludedBy: null },
      { id: 'a2', liveRemaining: 250, expiringSoon: 10, nearestExpiryMs: null, excludedBy: null },
    ],
    models: [],
    tps: {},
    recovery: {},
  },
};

const root = new Node('div');
card.mountCard(root, { ctx: fixtureCtx(STATUS), locale: 'zh', initialPanel: 'accounts' });
// Effects are scheduled; give them a turn to run (rest() is async).
await new Promise((done) => setTimeout(done, 60));

// ── assertions ─────────────────────────────────────────────────────────────
let failures = 0;
let checks = 0;
function check(name, condition, detail = '') {
  checks += 1;
  if (condition) {
    console.log(`  ok  ${name}`);
    return;
  }
  failures += 1;
  console.log(`  FAIL ${name}${detail ? '  ' + detail : ''}`);
}

// Wait until `ready()` says the tree is populated, instead of sleeping a fixed
// number of milliseconds. `mountCard` fetches before it renders, so the sleep is a
// race: 80ms was enough on an idle laptop and not enough when the whole suite ran
// the file right after another node process had the CPU. That made the region
// switcher assertion fail only in `run_tests.py`, which reads as "the switcher is
// broken" when the truth is "we looked too early". Polling removes the guess and
// costs nothing when the render is already done.
async function until(ready, { timeout = 3000, step = 10 } = {}) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (ready()) return true;
    await new Promise((done) => setTimeout(done, step));
  }
  return false;
}

// The pool table shows a balance per row, not a proportional share bar: upstream's
// account list has no bar, so a share percentage had nothing to say about a single
// account once the layout moved onto upstream's five columns.
const values = root.byClass('dsm-workbuddy-pool-credits-value');
const rows = root.byClass('dsm-workbuddy-pool-row');

check('one balance per account row', values.length === 2, `values=${values.length}`);
check('each row is a pool row', rows.length >= 2, `rows=${rows.length}`);
check('balances rendered', values.length === 2, `values=${values.length}`);

if (values.length === 2) {
  const text = values.map((node) => node.textContent);
  check('balance text is the account total', text[0] === '750', JSON.stringify(text));
}

// Sanity: the pool table itself rendered, so a green result is not an empty tree.
check('pool rows rendered', root.byClass('dsm-workbuddy-pool-row').length >= 3,
  `rows=${root.byClass('dsm-workbuddy-pool-row').length}`);

// ── probe result column ────────────────────────────────────────────────────
// A probe used to leave the row visually unchanged: the result sat in state and
// was never rendered, so "usable" and "unusable" looked identical. Assert the
// column exists for every row and that a result becomes a visible pill.
// The header row carries the same column classes, so exclude it: assertions below
// must look at data rows, otherwise the header text answers for every row.
const dataRows = root.byClass('dsm-workbuddy-pool-row')
  .filter((node) => !/pool-row-head/.test(node.className || ''));
const probeCols = dataRows
  .map((row) => row.byClass('dsm-workbuddy-pool-col-probe')[0])
  .filter(Boolean);
check('every row has a probe column', probeCols.length === dataRows.length,
  `cols=${probeCols.length} rows=${dataRows.length}`);
// An unprobed row shows NOTHING in the verdict cell. It used to print a dash, which reads
// as a value ("—" could be "no expiry") and put a stray glyph under a column the header
// calls 状态 — upstream leaves the cell empty until there is a verdict to show.
check('unprobed rows render no verdict',
  probeCols.every((node) => node.textContent.trim() === ''),
  JSON.stringify(probeCols.map((n) => n.textContent)));
// The probe column is text-only now: a pill class was an approximation of upstream's
// layout, which carries the result as a hint line in the probe column.
check('no result shown before probing',
  probeCols.every((node) => !/可用|失败|探测中/.test(node.textContent)),
  JSON.stringify(probeCols.map((n) => n.textContent)));

// Drive the real probe button on the first row and assert the outcome appears.
// This is the assertion that would have caught the original gap: the state was
// already there, so only a click-then-inspect test proves it reaches the screen.
// Two probes exist: the per-row 测试 button (upstream's wording, spends one credit) and the
// batch 测试勾选的账号 button. The row one is what this asserts, so it is identified by the
// row it sits in rather than by a label both share.
const probeButtons = dataRows
  .map((row) => row.findAll((node) => node.tagName === 'BUTTON'
    && /Probe|探测/.test(node.textContent))[0])
  .filter(Boolean);
check('a probe button exists', probeButtons.length >= 2, `buttons=${probeButtons.length}`);
if (probeButtons.length) {
  probeButtons[0].listeners.click?.();
  await new Promise((done) => setTimeout(done, 80));
  // Re-query: a state change re-renders the pool, so the nodes captured above are
  // detached by now and reading them would report "" no matter what was drawn.
  const liveRows = root.byClass('dsm-workbuddy-pool-row')
    .filter((node) => !/pool-row-head/.test(node.className || ''));
  const after = liveRows
    .map((row) => (row.byClass('dsm-workbuddy-pool-col-probe')[0] || {}).textContent || '')
    .join(' | ');
  check('probe result rendered after click', /可用|失败|探测中/.test(after), after.slice(0, 160));
  check('a successful probe reads as usable', /可用/.test(after), after.slice(0, 160));
}

// ── SDK tab ────────────────────────────────────────────────────────────────
// 桩必须给出 `GET /device-sdk` 的真实形状：这一页的每一行都取自那个快照，
// 喂 `/device` 只会让面板落进 sdkUnavailable 分支，断言随之失效。
const sdkRoot = new Node('div');
const deviceFixture = {
  ok: true,
  sdkEnabled: true,
  sdkFallbackToVirtual: true,
  sdkDir: '',
  tier: 'virtual',
  onWire: ['X-Machine-ID', 'X-Session-ID'],
  salt: { state: 'ok', path: 'C:/x/.workbuddy-device.json' },
  // 三元组，不是插件版本号：这一行回答"这份 SDK 给哪个宿主编译"。此前夹具写的是
  // '0.33.0'（插件版本），于是断言全绿而页面显示的是错东西——夹具比代码更容易骗过测试。
  sdk: { state: 'ready', bundle: 'win32-x64', path: '', platform: 'win32', arch: 'x64', runtime: 'python 3.12.0' },
  token: { state: 'ok', masked: 'abc123…', length: 3600, fetchedAtMs: Date.now() - 120000 },
};
const sdkCtx = {
  rest: async (path) => {
    if (path === '/status') return STATUS;
    if (path === '/device') return deviceFixture;
    if (path === '/device-sdk') return deviceFixture;
    if (path === '/device-profile') return { ok: true, mode: 'auto', accounts: {} };
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(sdkRoot, { ctx: sdkCtx, locale: 'zh', initialPanel: 'sdk' });
await new Promise((done) => setTimeout(done, 60));

const sdkText = sdkRoot.textContent || '';
check('sdk tier rendered', sdkText.includes('virtual') || /虚拟档|Virtual —/.test(sdkText), sdkText.slice(0, 160));
check('on-the-wire headers rendered', sdkText.includes('X-Machine-ID'), sdkText.slice(0, 200));
check('salt state rendered', sdkText.includes('ok'), sdkText.slice(0, 200));
check('token freshness rendered', /3600/.test(sdkText) || /2m ago|2 分钟/.test(sdkText), sdkText.slice(0, 240));
// 这一页的关键承诺：开关、看值、重取、清除都在。（清除只在有 token 时出现，
// 而桩里正有 token。）
const sdkButtons = sdkRoot.findAll((node) => node.tagName === 'BUTTON'
  && /显示|Show|复制|Copy|重新获取|Fetch again|清除|Clear/.test(node.textContent));
check('sdk dialog offers value actions', sdkButtons.length >= 3,
  `buttons=${sdkButtons.map((b) => b.textContent).join('|')}`);
const sdkMaster = sdkRoot.findAll((node) => node.tagName === 'INPUT'
  && /dsm-workbuddy-sdk-switch/.test((node.parentNode && node.parentNode.className) || ''));
check('sdk master switch rendered', sdkMaster.length >= 1, `switches=${sdkMaster.length}`);
check('sdk tab did not fall back to no-data',
  !sdkText.includes('暂无数据') && !sdkText.includes('No data'), sdkText.slice(0, 120));
// 「SDK」这一行必须是宿主三元组（`win32-x64`），不能是插件版本号。
// 后端曾经把 plugin_version.VERSION 填进 sdk.bundle，页面于是显示成 `0.33.0`：
// 看着像 SDK 的版本，实际答的是另一个问题，与 DSH 那一行对不上。
// 这里只断言渲染出来的是三元组；字段本身由后端那条 python 断言守着。
check('sdk bundle row shows the host triple',
  /(win32|darwin|linux)-(x64|arm64|ia32)/.test(sdkText),
  sdkText.slice(0, 200));

// ── promotion badge colour ─────────────────────────────────────────────────
// Upstream publishes a hex per promotion and paints the chip inline. We used to
// ignore it, so every chip came out brand blue and "限时免费" looked like any
// other badge. Render a model with a promo and assert the colour landed — and
// that a non-hex value is refused rather than passed into a style attribute.
const badgeRoot = new Node('div');
const promoModels = [{
  id: 'deepseek-v4-flash',
  name: 'DeepSeek V4 Flash',
  enabled: true,
  credits: 0.11,
  promotions: [
    { label: '限时免费', color: '#009273' },
    { label: '可疑注入', color: 'red;background:url(javascript:1)' },
  ],
}];
const badgeCtx = {
  rest: async (path) => {
    if (path === '/status') return STATUS;
    // The models tab reads /models/settings, not status.web.models.
    if (path.startsWith('/models/settings')) return { ok: true, models: promoModels };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(badgeRoot, { ctx: badgeCtx, locale: 'zh', initialPanel: 'models' });
await new Promise((done) => setTimeout(done, 60));

// Promotion chips moved to upstream's promo class; "pool-badge" was the old name for the
// same element, and the colour still has to reach the chip as an inline style.
const chips = badgeRoot.byClass('dsm-workbuddy-model-promo');
check('promotion chips rendered', chips.length >= 2, `chips=${chips.length}`);
if (chips.length) {
  const styled = chips.filter((node) => node.style && node.style.color);
  check('published hex applied to the chip', styled.some((n) => n.style.color === '#009273'),
    JSON.stringify(chips.map((n) => n.style && n.style.color)));
  const tinted = chips.filter((n) => n.style && /rgba\(0,\s*146,\s*115/.test(n.style.background || ''));
  check('background tint derives from the same hex', tinted.length >= 1,
    JSON.stringify(chips.map((n) => n.style && n.style.background)));
  const unsafe = chips.filter((n) => JSON.stringify(n.style || {}).includes('javascript:'));
  check('non-hex colour refused, not passed through', unsafe.length === 0,
    JSON.stringify(unsafe.map((n) => n.style)));
}

// ── channel activity strip (diag tab) ──────────────────────────────────────
// The Hermes counterpart of the upstream CodebuddyLive pill: /activity feeds a
// strip with today's requests, failures, median speed and the shim's verdict.
const diagRoot = new Node('div');
const diagCtx = {
  rest: async (path) => {
    if (path === '/status') return STATUS;
    if (path.startsWith('/activity')) {
      return {
        ok: true, requests: 992, failures: 23,
        speed: { samples: 735, p50_bps: 25823, p10_bps: 8294, p50_ms: 5594 },
        verdict: '通道已经稳住了，不需要自动切换',
      };
    }
    if (path.startsWith('/usage')) return { ok: true, count: 3, points: [] };
    if (path === '/device') return deviceFixture;
    if (path === '/benefits') return { ok: true, accounts: [] };
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(diagRoot, { ctx: diagCtx, locale: 'zh', initialPanel: 'diag' });
await new Promise((done) => setTimeout(done, 80));

// ── media panel ────────────────────────────────────────────────────────────
// The backend had media_models + image/video generation and the CLI exposed them;
// only the route and the UI were missing, so the capability was undiscoverable.
// The panel is reached at 能力 since its own 「生成」 tab was removed at the owner's
// request — same content, one fewer tab.
const mediaRoot = new Node('div');
const mediaCtx = {
  rest: async (path) => {
    if (path === '/status') return STATUS;
    if (path === '/media/models') {
      return {
        ok: true,
        images: [{ id: 'hunyuan-image-alpha', name: 'Hunyuan Image Alpha' }],
        videos: [{ id: 'kling-video-v3', name: 'Kling-Video-V3' }],
      };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(mediaRoot, { ctx: mediaCtx, locale: 'zh', initialPanel: 'capabilities' });
await new Promise((done) => setTimeout(done, 80));

const mediaText = mediaRoot.textContent || '';
check('media panel rendered', mediaText.includes('生成模型'), mediaText.slice(0, 100));
check('image models listed', mediaText.includes('hunyuan-image-alpha'), mediaText.slice(0, 220));
const mediaButtons = mediaRoot.findAll((node) => node.tagName === 'BUTTON'
  && /图像|视频/.test(node.textContent));
check('image/video toggle present', mediaButtons.length >= 2,
  `buttons=${mediaButtons.map(b => b.textContent).join('|')}`);
// Target the generate button by its class, not by text: the pool's own verbs also live
// in buttons with short labels, so a bare text match is one rename away from picking the
// wrong node.
const generate = mediaRoot.byClass('dsm-workbuddy-page-back')
  .filter((node) => node.tagName === 'BUTTON' && node.textContent.trim() === '生成');
check('generate button exists', generate.length >= 1, `buttons=${generate.length}`);
if (generate.length) {
  check('generate is disabled without a prompt', generate[0].attributes.disabled !== undefined,
    JSON.stringify(generate[0].attributes));
}

// The tab strip is the card's own navigation, and the owner asked for 设置 / 迁移 / 生成
// to be gone from it: those three were the SAME card cut three ways (the switches and the
// generation models now live inside 能力; export/import are file buttons on the account
// panel). A regression here is invisible in the panel assertions above — every panel still
// renders when mounted directly — so the strip itself is what has to be pinned.
const stripTabs = mediaRoot.byClass('dsm-workbuddy-panel-tab').map((n) => n.textContent.trim());
check('the tab strip has exactly the five upstream sections',
  stripTabs.join('|') === '账号|模型|能力|诊断|SDK', `tabs=${stripTabs.join('|')}`);
check('no 设置 tab', !stripTabs.includes('设置'), stripTabs.join('|'));
check('no 迁移 tab', !stripTabs.includes('迁移'), stripTabs.join('|'));
check('no 生成 tab', !stripTabs.includes('生成'), stripTabs.join('|'));

// ── region switcher ────────────────────────────────────────────────────────
// The panels read whichever region is chosen, so the control must exist and a
// switch must re-read with ?region=. Without it a CN-only install cannot tell
// whether it is hiding another region's accounts.
const regionCalls = [];
const regionCtx = {
  rest: async (path) => {
    regionCalls.push(path);
    if (path.startsWith('/status')) return STATUS;
    if (path === '/regions') {
      return { ok: true, regions: [
        { id: 'cn', label: 'CN', accounts: 2, enabled: true, locked: true },
        { id: 'global', label: 'Global', accounts: 0, enabled: false, locked: false },
      ] };
    }
    if (path === '/device') return deviceFixture;
    return { ok: true };
  },
};
const regionRoot = new Node('div');
card.mountCard(regionRoot, { ctx: regionCtx, locale: 'zh', initialPanel: 'accounts' });
await until(() => regionRoot.byClass('dsm-workbuddy-tab').length > 0);

// 地区切换器现在就是那一排 region tab（上游的版式），不再有单独的
// `全部/CN/GLOBAL` 行。断言跟着当前实现走：找 tab、点 tab、看它有没有带
// `?region=` 重新读。此前断言找的是已删除的 `dsm-workbuddy-region-switch`，
// 那条一直没跑过——切换器根本没渲染出来时它就 fail，渲染出来时它找的又是
// 不存在的类名，两种情形都说明不了功能好坏。
const regionTabs = regionRoot.byClass('dsm-workbuddy-tab');
check('region switcher rendered', regionTabs.length >= 1, `count=${regionTabs.length}`);
if (regionTabs.length) {
  // 桩的初始 region 是空串（"全部"），所以两个 tab 都不该是按下状态：
  // `aria-pressed` 只在 `region === row.id` 时为真。这里断言"确实没有假装选中"，
  // 而不是要求必有一个选中——后者会把空选中这个正确行为判成失败。
  const pressed = regionTabs.filter((node) => node.attributes['aria-pressed'] === 'true');
  check('no region is pressed while the scope is "all"',
    pressed.length === 0,
    JSON.stringify(regionTabs.map((n) => [n.textContent, n.attributes['aria-pressed']])));
  // 点 CN 之后那一个才该变成按下状态——这才是"选中"真正被画出来的证据。
  const cn = regionTabs.find((node) => node.textContent === 'CN');
  if (cn && cn.listeners.click) {
    regionCalls.length = 0;
    cn.listeners.click();
    await until(() => regionCalls.some((p) => p.includes('region=cn')), { timeout: 800 });
    check('switching region re-reads with ?region=cn',
      regionCalls.some((p) => p.includes('region=cn')), JSON.stringify(regionCalls.slice(0, 3)));
    const after = regionRoot.byClass('dsm-workbuddy-tab')
      .filter((node) => node.attributes['aria-pressed'] === 'true')
      .map((node) => node.textContent);
    check('the clicked region becomes the pressed one',
      after.length === 1 && after[0] === 'CN', JSON.stringify(after));
  } else {
    check('switching region re-reads with ?region=cn', false,
      `cn=${Boolean(cn)} click=${Boolean(cn && cn.listeners.click)}`);
  }
}

// ── first paint uses detail=fast ───────────────────────────────────────────
// A full status read waits on the billing round-trip (~3.6s measured here); the
// card must ask for the cheap local read first so it is never blank that long.
const paintCalls = [];
const paintCtx = {
  rest: async (path) => {
    paintCalls.push(path);
    if (path.startsWith('/status')) return STATUS;
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
const paintRoot = new Node('div');
card.mountCard(paintRoot, { ctx: paintCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 80));

const firstStatus = paintCalls.find((p) => p.startsWith('/status'));
check('a status read happens on mount', Boolean(firstStatus), JSON.stringify(paintCalls.slice(0, 3)));
check('first status read asks for detail=fast',
  Boolean(firstStatus && firstStatus.includes('detail=fast')),
  String(firstStatus));

// ── pool warning + orphaned members ────────────────────────────────────────
// A pool switched on with nobody usable makes every batch button do nothing; the
// warning must name which state it is. Orphaned members must be listed, not
// dropped, or a user cannot tell "removed here" from "that sign-in is gone".
const warnRoot = new Node('div');
const warnStatus = JSON.parse(JSON.stringify(STATUS));
warnStatus.web.pool.warning = {
  kind: 'no-candidate',
  message: '账号池已开启，但没有勾选任何账号',
};
warnStatus.web.pool.ghostMembers = [
  { id: 'acct_gone_1', name: 'acct_gone_1' },
];
const warnCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return warnStatus;
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(warnRoot, { ctx: warnCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 80));

const warnings = warnRoot.byClass('dsm-workbuddy-pool-warning');
check('pool warning rendered', warnings.length >= 1, `count=${warnings.length}`);
if (warnings.length) {
  check('warning carries the backend message',
    warnings[0].textContent.includes('没有勾选任何账号'), warnings[0].textContent.slice(0, 80));
  check('warning class names the kind',
    (warnings[0].className || '').includes('no-candidate'), warnings[0].className);
}
const ghostBlock = warnRoot.byClass('dsm-workbuddy-pool-ghosts');
check('orphaned members surfaced', ghostBlock.length === 1, `count=${ghostBlock.length}`);
if (ghostBlock.length) {
  check('orphan id is visible', ghostBlock[0].textContent.includes('acct_gone_1'),
    ghostBlock[0].textContent.slice(0, 100));
}

// ── batch progress ─────────────────────────────────────────────────────────
// A batch is one blocking call; the button's `disabled` is the same whether it
// just started or one account is hanging. Progress must reach the DOM.
const batchRoot = new Node('div');
const batchStatus = JSON.parse(JSON.stringify(STATUS));
batchStatus.web.pool.memberAccountIds = ['a1', 'a2'];
batchStatus.web.pool.effectiveMemberAccountIds = ['a1', 'a2'];
let batchStarted = false;
let batchPolls = 0;
const batchCtx = {
  rest: async (path, opts) => {
    if (path.startsWith('/status')) return batchStatus;
    if (path === '/pool/checkin' && opts && opts.method === 'POST') {
      batchStarted = true;
      return { ok: true, rows: [], batch_id: 'batch123' };
    }
    if (path.startsWith('/pool/batch/')) {
      batchPolls += 1;
      // First poll: running at 1/2. Second: finished.
      return batchPolls === 1
        ? { ok: true, state: 'running', done: 1, total: 2, rows: [] }
        : { ok: true, state: 'done', done: 2, total: 2, rows: [] };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(batchRoot, { ctx: batchCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 100));

const checkinButton = batchRoot.findAll((node) => node.tagName === 'BUTTON'
  && node.textContent.trim() === '签到勾选的账号')[0];
check('batch check-in button rendered', Boolean(checkinButton),
  `buttons=${batchRoot.findAll(n => n.tagName === 'BUTTON').length}`);
if (checkinButton && checkinButton.listeners.click) {
  checkinButton.listeners.click();
  await new Promise((done) => setTimeout(done, 700));
  check('post started the batch', batchStarted);
  check('progress was polled', batchPolls >= 1, `polls=${batchPolls}`);
  const bars = batchRoot.byClass('dsm-workbuddy-batch-progress');
  check('progress surfaced after the batch', bars.length >= 1, `bars=${bars.length}`);
  if (bars.length) {
    check('progress reads n/total', /\d\/\d/.test(bars[0].textContent), bars[0].textContent.slice(0, 40));
  }
}

// ── draft membership ───────────────────────────────────────────────────────
// A checkbox that posts on every click turns one wrong tap into a committed
// change to which accounts may spend money. Toggling must stay local until Save.
const draftCalls = [];
const draftStatus = JSON.parse(JSON.stringify(STATUS));
draftStatus.web.pool.memberAccountIds = ['a1'];
const draftCtx = {
  rest: async (path, opts) => {
    draftCalls.push(path);
    if (path.startsWith('/status')) return draftStatus;
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
const draftRoot = new Node('div');
card.mountCard(draftRoot, { ctx: draftCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 100));

// a2 starts unchecked; ticking it must NOT post a save.
const boxes = draftRoot.findAll((n) => n.attributes && n.attributes.type === 'checkbox'
  && (n.className || '').includes('pool-account-select'));
check('two member checkboxes rendered', boxes.length === 2, `count=${boxes.length}`);
if (boxes.length >= 2) {
  draftCalls.length = 0;
  boxes[1].listeners.change?.({ target: { checked: true } });
  await new Promise((done) => setTimeout(done, 60));
  check('toggling does not post a save',
    !draftCalls.includes('/pool/members'), JSON.stringify(draftCalls.slice(0, 4)));

  const banner = draftRoot.byClass('dsm-workbuddy-pool-draft');
  check('unsaved banner appears', banner.length === 1, `count=${banner.length}`);
  if (banner.length) {
    check('banner says unsaved', banner[0].textContent.includes('保存后生效'),
      banner[0].textContent.slice(0, 60));
    // The save button moved out of the banner into the save bar, which owns BOTH drafts
    // (selection and 更多设置) so one button commits the whole decision.
    const saveBar = draftRoot.byClass('dsm-workbuddy-pool-save-bar');
    check('save bar appears with the banner', saveBar.length === 1, `count=${saveBar.length}`);
    const saveBtn = (saveBar[0] || new Node('div')).findAll((n) => n.tagName === 'BUTTON'
      && n.textContent.trim() === '保存')[0];
    check('save button present', Boolean(saveBtn),
      `buttons=${(saveBar[0] || new Node('div')).findAll(n => n.tagName === 'BUTTON').length}`);
    if (saveBtn && saveBtn.listeners.click) {
      draftCalls.length = 0;
      saveBtn.listeners.click();
      await new Promise((done) => setTimeout(done, 80));
      check('save posts the draft', draftCalls.includes('/pool/members'),
        JSON.stringify(draftCalls.slice(0, 4)));
    }
  }
}

// ── check-in column + capability gate ──────────────────────────────────────
// The backend published `checkinSupported` and nothing read it, so an enterprise
// seat showed a check-in button the upstream answers 10001 to. The column now
// carries today's mark and the exclusion reason instead of a bare expiry.
const capRoot = new Node('div');
const capStatus = JSON.parse(JSON.stringify(STATUS));
capStatus.web.poolCheckinToday = ['a1'];
capStatus.web.poolAccounts = [
  { id: 'a1', excludedBy: null, canCheckin: true },
  { id: 'a2', excludedBy: 'credential-invalid', canCheckin: false },
];
const capCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return capStatus;
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(capRoot, { ctx: capCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 100));

const checkinCells = capRoot.byClass('dsm-workbuddy-pool-col-checkin')
  .filter((node) => !(node.parentNode && /pool-row-head/.test(node.parentNode.className || '')));
check('check-in column rendered per row', checkinCells.length >= 2, `cells=${checkinCells.length}`);
const cellText = checkinCells.map((c) => c.textContent).join(' | ');
check('a signed row says so', cellText.includes('今日已签'), cellText.slice(0, 160));
// The code must be TRANSLATED, not printed: an unknown code renders nothing, a known
// one renders its sentence from the card own locale table.
check('an excluded row carries the reason', cellText.includes('凭据失效'), cellText.slice(0, 160));
check('the raw code is not shown', !cellText.includes('credential-invalid'), cellText.slice(0, 160));

// ── device tier switch ─────────────────────────────────────────────────────
// Upstream's device-profile route. The switch must take effect immediately —
// there is deliberately no Save step, because the control exists to answer
// "what does this machine claim on the wire".
const tierCalls = [];
const tierCtx = {
  rest: async (path, opts) => {
    tierCalls.push(path);
    if (path.startsWith('/status')) return STATUS;
    if (path === '/device') return deviceFixture;
    if (path === '/device-profile') {
      if (opts && opts.method === 'POST') {
        return { ok: true, mode: (opts.body || {}).mode || 'auto', modeSource: 'stored', accounts: {} };
      }
      return { ok: true, mode: 'auto', modeSource: 'config', accounts: {}, availableTiers: ['virtual', 'real'] };
    }
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
const tierRoot = new Node('div');
card.mountCard(tierRoot, { ctx: tierCtx, locale: 'zh', initialPanel: 'sdk' });
await new Promise((done) => setTimeout(done, 120));

const tierButtons = tierRoot.findAll((n) => n.tagName === 'BUTTON'
  && ['跟随配置', '虚拟', '真实'].includes(n.textContent.trim()));
check('three tiers offered', tierButtons.length === 3,
  `labels=${tierButtons.map((b) => b.textContent).join('|')}`);
const autoBtn = tierButtons.find((b) => b.textContent.trim() === '跟随配置');
check('stored mode is marked active',
  autoBtn && autoBtn.attributes['aria-pressed'] === 'true',
  JSON.stringify(tierButtons.map((b) => b.attributes['aria-pressed'])));
const realBtn = tierButtons.find((b) => b.textContent.trim() === '真实');
if (realBtn && realBtn.listeners.click) {
  tierCalls.length = 0;
  realBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 80));
  check('switching tier posts immediately (no draft)', tierCalls.includes('/device-profile'),
    JSON.stringify(tierCalls.slice(0, 4)));
}

// ── probe size picker ──────────────────────────────────────────────────────
// The backend published `probeInputTokens` and a five-choice set; the card never
// offered it, so the size was always the module default. The size IS the question a
// probe asks ("can it serve a body this big"), so it has to be choosable.
const sizeRoot = new Node('div');
const sizeCalls = [];
const sizeStatus = JSON.parse(JSON.stringify(STATUS));
sizeStatus.web.pool.memberAccountIds = ['a1'];
sizeStatus.web.pool.probeInputTokens = 25000;
const sizeCtx = {
  rest: async (path, opts) => {
    sizeCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return sizeStatus;
    if (path === '/pool/probe') return { ok: true, rows: [], batch_id: 'b1' };
    if (path.startsWith('/pool/batch/')) return { ok: true, state: 'done', done: 1, total: 1, rows: [] };
    // The fake backend must reflect the save, or the assertion below would be reading a
    // stale document and proving nothing about the real round-trip.
    if (path === '/pool/prefs' && opts && opts.body) {
      if (opts.body.probe_input_tokens !== undefined) {
        sizeStatus.web.pool.probeInputTokens = opts.body.probe_input_tokens;
      }
      if (opts.body.target_model !== undefined) {
        sizeStatus.web.pool.targetModelId = opts.body.target_model;
      }
      return { ok: true };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(sizeRoot, { ctx: sizeCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 100));

// The panel has more than one <select> (the ordering rule is one), so pick by content:
// the size picker is the one offering a K-suffixed option.
const allSelects = sizeRoot.findAll((n) => n.tagName === 'SELECT');
const sizeSelect = allSelects.find((s) => /万 token|默认/.test(s.textContent));
check('probe size picker rendered', Boolean(sizeSelect),
  `selects=${allSelects.length} texts=${allSelects.map(s => s.textContent.slice(0, 20)).join('|')}`);
if (sizeSelect) {
  check('default option present', sizeSelect.textContent.includes('默认'),
    sizeSelect.textContent.slice(0, 60));
  check('choices offered', sizeSelect.textContent.includes('1 万 token'),
    sizeSelect.textContent.slice(0, 80));
  // Changing the picker must reach the request: a picker that does not change what is
  // sent is decoration. The button element is re-read after the change, because the
  // earlier reference holds the closure from before the state update.
  check('size picker has a change listener', typeof sizeSelect.listeners.change === 'function',
    JSON.stringify(Object.keys(sizeSelect.listeners || {})));
  sizeSelect.listeners.change({ target: { value: '10000' } });
  // The stub re-renders on a state change, which REPLACES the nodes. Every reference
  // taken before that point is stale, so re-query by content instead of reusing.
  await new Promise((done) => setTimeout(done, 120));
  const liveSelect = sizeRoot.findAll((n) => n.tagName === 'SELECT'
    && /万 token|默认/.test(n.textContent))[0];
  check('the picker shows the chosen size',
    Boolean(liveSelect && String(liveSelect.value) === '10000'),
    liveSelect ? String(liveSelect.value) : 'no select');

  // 更多设置 is a DRAFT now, like the member checkboxes: a picker that posted on change
  // would let a half-finished edit (new size, old model) reach the pool. So the batch
  // probe must be refused while the draft is dirty, and the saved value is what runs.
  // Labelled 测试勾选的账号 (upstream's row.poolTestAll). The cost note moved to the title
  // attribute, so the label no longer contains 积分.
  const probeBtn = sizeRoot.findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.trim() === '\u6d4b\u8bd5\u52fe\u9009\u7684\u8d26\u53f7')[0];
  check('probe button found', Boolean(probeBtn),
    'buttons=' + sizeRoot.findAll(n => n.tagName === 'BUTTON').length);
  check('an unsaved size blocks the batch probe', Boolean(probeBtn && probeBtn.disabled),
    'disabled=' + String(probeBtn && probeBtn.disabled));

  // Saving writes both preferences through one route, then the probe uses the saved value.
  const saveBar = sizeRoot.byClass('dsm-workbuddy-pool-save-bar');
  check('save bar appears for the prefs draft', saveBar.length === 1, `count=${saveBar.length}`);
  const saveBtn = (saveBar[0] || new Node('div')).findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.trim() === '保存')[0];
  if (saveBtn && saveBtn.listeners.click) {
    sizeCalls.length = 0;
    saveBtn.listeners.click();
    await new Promise((done) => setTimeout(done, 150));
    const prefs = sizeCalls.filter((c) => c.path === '/pool/prefs').pop();
    check('saving posts the size to /pool/prefs',
      Boolean(prefs && prefs.body && prefs.body.probe_input_tokens === 10000),
      JSON.stringify(prefs && prefs.body));
  }

  // Now the probe runs with the value the pool has stored.
  const liveProbe = sizeRoot.findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.indexOf('\u63a2\u6d4b') >= 0
    && n.textContent.indexOf('\u79ef\u5206') >= 0)[0];
  if (liveProbe && liveProbe.listeners.click && !liveProbe.disabled) {
    sizeCalls.length = 0;
    liveProbe.listeners.click();
    await new Promise((done) => setTimeout(done, 250));
    const sent = sizeCalls.filter((c) => c.path === '/pool/probe').pop();
    check('the saved size reaches the request',
      Boolean(sent && sent.body && sent.body.input_tokens === 10000),
      JSON.stringify(sent && sent.body) + ' | all calls: ' + JSON.stringify(sizeCalls.map(c => c.path)));
  }
}

// ── new-model badge ────────────────────────────────────────────────────────
// `roster_seen` has recorded first-sighting since it was written, and no screen showed
// it: the model list looked identical whether or not a new option had appeared.
const newRoot = new Node('div');
const newCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return STATUS;
    if (path.startsWith('/models/settings')) {
      return { ok: true, models: {
        'fresh-model': { name: 'Fresh', enabled: true, new: true, first_seen: 1795000000 },
        'old-model': { name: 'Old', enabled: true, new: false },
      } };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(newRoot, { ctx: newCtx, locale: 'zh', initialPanel: 'models' });
await new Promise((done) => setTimeout(done, 120));

// The marker moved to upstream's label class when the model card adopted its layout;
// "badge-new" was this project's own name for the same thing.
const newBadges = newRoot.byClass('dsm-workbuddy-model-label-new');
check('a new model is marked', newBadges.length === 1, `badges=${newBadges.length}`);
if (newBadges.length) {
  check('the badge says new', newBadges[0].textContent.trim() === '新',
    newBadges[0].textContent);
  // The hint explains first-seen-locally; the wording changed with the layout, so match
  // the term it actually uses rather than a phrase from the old copy.
  check('the badge carries first-seen in its tooltip',
    String(newBadges[0].attributes.title || '').indexOf('首次见到') >= 0,
    String(newBadges[0].attributes.title));
}

// ── per-account device identity ────────────────────────────────────────────
// The backend accepted `kind: "account"` from the day /device-profile landed, and no UI
// ever sent it — pinning a machineId meant editing device-profile.json by hand.
const idStatus = JSON.parse(JSON.stringify(STATUS));
idStatus.accounts = [{ id: 'a1', nickname: 'Acct One', uid: 'u1' }];
const idRoot = new Node('div');
const idCalls = [];
const idCtx = {
  rest: async (path, opts) => {
    idCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return idStatus;
    if (path === '/device') return deviceFixture;
    if (path === '/device-profile') {
      if (opts && opts.method === 'POST') {
        return { ok: true, mode: 'auto', accounts: { a1: { machineId: (opts.body || {}).machineId } } };
      }
      return { ok: true, mode: 'auto', accounts: {}, availableTiers: ['virtual', 'real'] };
    }
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(idRoot, { ctx: idCtx, locale: 'zh', initialPanel: 'sdk' });
await new Promise((done) => setTimeout(done, 130));

// Identity rows carry their own class (`.dsm-workbuddy-idrow`) since the pref row's flex
// layout squeezed the account name into one character per line. Locate the inputs inside
// that row rather than the whole page. The page now also carries the SDK-directory field, so counting
// every INPUT would report 3 and, worse, hand `idInputs[0]` to the wrong field — the test would
// then type a machineId into the directory box and assert on a request nobody made.
const idInputs = idRoot.findAll((n) => {
  if (n.tagName !== 'INPUT') return false;
  if (String(n.attributes.type || 'text') !== 'text') return false;
  const row = n.parentNode && n.parentNode.parentNode;
  return Boolean(row && /dsm-workbuddy-idrow/.test(row.className || ''));
});
check('two identity inputs per account', idInputs.length === 2, `inputs=${idInputs.length}`);
// The blank-means-derive contract lives in the row's hint, not in the field placeholder:
// the placeholder names the field, and the hint next to the account name explains what an
// empty value does. Assert the contract is visible at all, wherever it sits.
const idText = idRoot.findAll((n) => /dsm-workbuddy-pref-hint/.test(n.className || ''))
  .map((n) => n.textContent).join(' ');
check('the blank-means-derive contract is stated',
  /留空/.test(idText) || String(idInputs[0].attributes.placeholder || '').indexOf('留空') >= 0,
  idText.slice(0, 120));
  idInputs[0].listeners.input?.({ target: { value: 'a'.repeat(36) } });
  await new Promise((done) => setTimeout(done, 80));
  // Scoped to the identity row: the page also has an "SDK 目录" save button, and `[0]` would
  // pick that one up, leaving the real save unclicked and the assertions below comparing
  // against a write nobody made.
  const saveBtn = idRoot.findAll((n) => {
    if (n.tagName !== 'BUTTON' || n.textContent.trim() !== '保存') return false;
    const row = n.parentNode && n.parentNode.parentNode;
    return Boolean(row && /dsm-workbuddy-idrow/.test(row.className || ''));
  })[0];
  check('a save button exists', Boolean(saveBtn), 'no save button');
  if (saveBtn && saveBtn.listeners.click) {
    idCalls.length = 0;
    saveBtn.listeners.click();
    await new Promise((done) => setTimeout(done, 150));
    const sent = idCalls.filter((c) => c.path === '/device-profile').pop();
    check('the override is posted as kind=account',
      Boolean(sent && sent.body && sent.body.kind === 'account' && sent.body.accountId === 'a1'),
      JSON.stringify(sent && sent.body));
    check('the typed machineId is sent',
      Boolean(sent && sent.body && sent.body.machineId === 'a'.repeat(36)),
      JSON.stringify(sent && sent.body && sent.body.machineId));
  }

// ── poll interval picker ───────────────────────────────────────────────────
// The card had no whole-card refresh at all: a signed-in account or a changed balance
// only appeared after a manual click. The backend publishes both the stored interval and
// the allowed choices so the picker offers exactly what it will accept.
const pollRoot = new Node('div');
const pollCalls = [];
const pollStatus = JSON.parse(JSON.stringify(STATUS));
pollStatus.web.pool.pollIntervalMs = 300000;
pollStatus.web.pool.pollIntervalChoices = [0, 60000, 120000, 300000, 600000, 1800000];
const pollCtx = {
  rest: async (path, opts) => {
    pollCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return pollStatus;
    if (path === '/settings') return { ok: true, changed: (opts && opts.body) || {} };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(pollRoot, { ctx: pollCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 120));

const pollButtons = pollRoot.findAll((n) => n.tagName === 'BUTTON'
  && /分钟|关闭/.test(n.textContent));
check('interval choices are offered', pollButtons.length === 6, `buttons=${pollButtons.length}`);
const active = pollButtons.find((b) => b.attributes['aria-pressed'] === 'true');
check('the stored interval is marked active',
  Boolean(active && active.textContent.indexOf('5') >= 0),
  active ? active.textContent : 'none');
const offBtn = pollButtons.find((b) => b.textContent.trim() === '关闭');
if (offBtn && offBtn.listeners.click) {
  pollCalls.length = 0;
  offBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 150));
  const sent = pollCalls.find((c) => c.path === '/settings');
  check('choosing an interval persists it',
    Boolean(sent && sent.body && sent.body.poll_interval_ms === 0),
    JSON.stringify(sent && sent.body));
}

// ── shim capability switches ───────────────────────────────────────────────
// keep_prompt_last / usage_identity / session_title have been in DEFAULT_SETTINGS since
// the shim was written; no route or UI exposed them, so changing one meant editing
// shim-settings.json by hand.
const swRoot = new Node('div');
const swCalls = [];
const swCtx = {
  rest: async (path, opts) => {
    swCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return STATUS;
    if (path === '/plugin-settings') {
      return { ok: true, auto_checkin: false, channel_continue: false,
        keep_prompt_last: false, usage_identity: true, session_title: { enabled: false } };
    }
    if (path === '/settings') return { ok: true, changed: (opts && opts.body) || {} };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
// ⚠️ `CapabilitiesPanel` now composes the switches and the generation models, which used
// to be their own tabs ("设置" and "生成"). Both mounts therefore open 能力: that is where
// the controls these checks look for actually render, and mounting them at a tab that no
// longer exists would silently render the default panel and fail for the wrong reason.
card.mountCard(swRoot, { ctx: swCtx, locale: 'zh', initialPanel: 'capabilities' });
await new Promise((done) => setTimeout(done, 130));

const swText = swRoot.textContent || '';
// The 能力 panel is now the ONLY home for these. Before the merge they rendered on a
// 「设置」 tab of their own, so anything that silently dropped one section out of the
// composition would have left that tab's own checks to catch it — with the tab gone,
// these three lines are the only thing between a refactor and a vanished switch row.
check('keep-prompt-last switch rendered', swText.includes('保留真实提示词'), swText.slice(0, 120));
check('usage-identity switch rendered', swText.includes('CLI 身份头'), swText.slice(0, 160));
check('session-title switch rendered', swText.includes('会话标题生成'), swText.slice(0, 200));
// The generation models were a 「生成」 tab; they must be here too.
check('能力 holds the generation models',
  swText.includes('生成模型') || swRoot.byClass('dsm-workbuddy-media-tab').length > 0,
  swText.slice(0, 260));
// And the read-only vision roster (the panel's original content) must still be there, so
// the merge composed three sections instead of replacing the one it landed in.
check('能力 still lists the vision roster', /图片: \d+\/\d+/.test(swText), swText.slice(0, 320));
// Structure, not just text: three sections must be distinct nodes. Concatenating them into
// one undifferentiated block would still contain every string above while reading as a
// wall of switches, which is the thing the wrapper exists to prevent.
const capSections = swRoot.byClass('dsm-workbuddy-cap-section');
check('能力 renders three separate sections', capSections.length === 3,
  `sections=${capSections.length}`);

// The stored value must drive the checkbox, not the default.
const swBoxes = swRoot.findAll((n) => n.attributes && n.attributes.type === 'checkbox');
check('all switches present', swBoxes.length >= 5, `checkboxes=${boxes.length}`);
// checked is set on the node property, not as an attribute, so read it there.
// The seeded switch must be ON and a defaulted one must be OFF. Naming them instead of
// counting means a new switch cannot break this assertion.
const seeded = boxForLabel(swRoot, 'CLI 身份头');
check('the stored true is reflected', Boolean(seeded && seeded.checked === true),
  seeded ? `checked=${seeded.checked}` : 'the switch was not found');

// And toggling must persist, not just repaint.
const target = swBoxes[0];
if (target && target.listeners.change) {
  swCalls.length = 0;
  target.listeners.change({ target: { checked: true } });
  await new Promise((done) => setTimeout(done, 150));
  const sent = swCalls.find((c) => c.path === '/settings');
  check('toggling a switch persists it', Boolean(sent && sent.body), JSON.stringify(sent && sent.body));
}

// ── reasoning tier ─────────────────────────────────────────────────────────
// `default_reasoning` was only ever DISPLAYED. The backend accepts it (and documents
// `null` as the clear sentinel), so the effort a model runs at was not adjustable here.
const rtRoot = new Node('div');
const rtCalls = [];
const rtCtx = {
  rest: async (path, opts) => {
    rtCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return STATUS;
    if (path.startsWith('/models/settings')) {
      return { ok: true, models: {
        'm-off': { name: 'Offable', enabled: true, allow_off: true,
          reasoning_options: ['low', 'high'], default_reasoning: 'high' },
        'm-locked': { name: 'Locked', enabled: true, allow_off: false,
          reasoning_options: ['low'], default_reasoning: 'low' },
      } };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(rtRoot, { ctx: rtCtx, locale: 'zh', initialPanel: 'models' });
await new Promise((done) => setTimeout(done, 140));

// ids are sorted, so m-locked renders before m-off. Pick by content, not by index.
const allTier = rtRoot.findAll((n) => n.tagName === 'SELECT' && /\u8ddf\u968f\u4e0a\u6e38|low|high/.test(n.textContent));
const offSelect = allTier.find((s) => s.textContent.includes('high'));
const lockSelect = allTier.find((s) => s.textContent.includes('low') && !s.textContent.includes('high'));
const rtSelects = [offSelect, lockSelect].filter(Boolean);
check('a reasoning picker is rendered', rtSelects.length >= 2, `selects=${rtSelects.length}`);
if (rtSelects.length) {
  check('the follow-upstream option is offered',
    rtSelects[0].textContent.includes('跟随上游'), rtSelects[0].textContent.slice(0, 60));
  check('the model can turn reasoning off',
    rtSelects[0].textContent.includes('关闭思考'), rtSelects[0].textContent.slice(0, 80));
  check('a model that refuses off does not offer it',
    !rtSelects[1].textContent.includes('关闭思考'), rtSelects[1].textContent.slice(0, 60));
  // Changing the tier must post, and choosing "follow upstream" must send null — the
  // documented clear sentinel — not an empty string that would be stored as a value.
  rtCalls.length = 0;
  rtSelects[0].listeners.change({ target: { value: '' } });
  await new Promise((done) => setTimeout(done, 150));
  const sent = rtCalls.find((c) => c.path.startsWith('/models/settings'));
  const patch = (sent && sent.body && sent.body.models && sent.body.models['m-off']) || null;
  check('the tier change is posted', Boolean(patch), JSON.stringify(sent && sent.body));
  check('clearing sends null, not an empty string',
    Boolean(patch && patch.default_reasoning === null), JSON.stringify(patch));
}

// ── credential health ──────────────────────────────────────────────────────
// `/accounts/health` distinguishes rejected / signed-out / merely-unprobed, and carries
// its own advice. Nothing called it, so a refused credential rendered identically to a
// healthy one until a request failed.
const healthRoot = new Node('div');
const healthStatus = JSON.parse(JSON.stringify(STATUS));
const healthCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return healthStatus;
    if (path === '/accounts/health') {
      return { ok: true, rejected: ['acct_bad'], signed_out: false,
        unknown: ['acct_a'], total: 2,
        recovery: 'refresh once, then switch accounts' };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(healthRoot, { ctx: healthCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 150));

const healthText = healthRoot.textContent || '';
check('a rejected credential is surfaced', healthText.includes('凭据被拒'), healthText.slice(0, 160));
check('the rejected account is named', healthText.includes('acct_bad'), healthText.slice(0, 200));
check('the backend advice is shown', healthText.includes('refresh once'), healthText.slice(0, 240));
check('a healthy install shows no rejection',
  !healthText.includes('还没有登录任何账号'), healthText.slice(0, 200));

// A signed-out install gets its own message, because the remedy is different.
const outRoot = new Node('div');
const outCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return healthStatus;
    if (path === '/accounts/health') return { ok: true, rejected: [], signed_out: true, unknown: [] };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(outRoot, { ctx: outCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 150));
check('a signed-out install says so',
  (outRoot.textContent || '').includes('还没有登录任何账号'), (outRoot.textContent || '').slice(0, 160));

// ── native context option ──────────────────────────────────────────────────
// `_context_window` returns the model's own ceiling when the stored value is absent, so
// clearing the key IS the "follow the model" choice (upstream #215). The card offered only
// fixed sizes, so a user could never hand the choice back to the model.
const ctxRoot = new Node('div');
const ctxCalls = [];
const ctxCtx = {
  rest: async (path, opts) => {
    ctxCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return STATUS;
    if (path.startsWith('/models/settings')) {
      return { ok: true, models: {
        'm-wide': { name: 'Wide', enabled: true, max_input: 1000000, context_window: 200000 },
      } };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(ctxRoot, { ctx: ctxCtx, locale: 'zh', initialPanel: 'models' });
await new Promise((done) => setTimeout(done, 140));

const ctxText = ctxRoot.textContent || '';
check('a native option is offered', ctxText.includes('跟随模型'), ctxText.slice(0, 140));
// Only sizes BELOW the ceiling are offered: a 500K and 1M radio for a 1M model would both
// resolve to the same effective window.
check('the ceiling itself is the native option, not a fixed radio',
  !ctxText.includes('1000K'), ctxText.slice(0, 200));

const ctxRadios = ctxRoot.findAll((n) => n.attributes && n.attributes.type === 'radio');
check('radios rendered', ctxRadios.length >= 2, `radios=${ctxRadios.length}`);
const nativeRadio = ctxRadios[0];
if (nativeRadio && nativeRadio.listeners.change) {
  ctxCalls.length = 0;
  nativeRadio.listeners.change({ target: { checked: true } });
  await new Promise((done) => setTimeout(done, 150));
  const sent = ctxCalls.find((c) => c.path.startsWith('/models/settings'));
  const patch = (sent && sent.body && sent.body.models && sent.body.models['m-wide']) || null;
  check('choosing native clears the key with null',
    Boolean(patch && patch.context_window === null), JSON.stringify(patch));
  // The two regions are separate catalogs, so a write that does not name its
  // region lands in the wrong one. Assert the region travels with the write.
  check('a settings write names its region',
    Boolean(sent && sent.body && sent.body.region), JSON.stringify(sent && sent.body));
}

// ── spending-tool opt-ins ──────────────────────────────────────────────────
// Both media tools were registered unconditionally, so an agent could bill credits on its
// own initiative with no way to withdraw them. Upstream defaults them off because an absent
// preference is not consent for a tool that spends money.
const optRoot = new Node('div');
const optCalls = [];
const optCtx = {
  rest: async (path, opts) => {
    optCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return STATUS;
    if (path === '/plugin-settings') {
      return { ok: true, auto_checkin: false, channel_continue: false,
        keep_prompt_last: false, usage_identity: false, session_title: { enabled: false },
        image_tool: false, video_tool: true };
    }
    if (path === '/settings') return { ok: true, changed: (opts && opts.body) || {} };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(optRoot, { ctx: optCtx, locale: 'zh', initialPanel: 'capabilities' });
await new Promise((done) => setTimeout(done, 140));

const optText = optRoot.textContent || '';
check('image tool switch rendered', optText.includes('图片生成工具'), optText.slice(0, 240));
check('video tool switch rendered', optText.includes('视频生成工具'), optText.slice(0, 300));
check('the hint says it costs credits', optText.includes('消耗积分'), optText.slice(0, 300));

// The stored values must drive the checkboxes: image off, video on.
const optBoxes = optRoot.findAll((n) => n.attributes && n.attributes.type === 'checkbox');
const videoBox = boxForLabel(optRoot, '视频生成工具');
const imageBox = boxForLabel(optRoot, '图片生成工具');
check('the enabled tool is checked', Boolean(videoBox && videoBox.checked === true),
  videoBox ? `video=${videoBox.checked}` : 'the video switch was not found');
check('the disabled tool is not', Boolean(imageBox && imageBox.checked !== true),
  imageBox ? `image=${imageBox.checked}` : 'the image switch was not found');

// Toggling must persist the exact key the registration path reads.
const imageLabelIndex = optText.indexOf('图片生成工具');
if (imageBox && imageBox.listeners.change) {
  optCalls.length = 0;
  imageBox.listeners.change({ target: { checked: true } });
  await new Promise((done) => setTimeout(done, 150));
  const sent = optCalls.find((c) => c.path === '/settings');
  check('toggling the image tool persists image_tool',
    Boolean(sent && sent.body && sent.body.image_tool === true), JSON.stringify(sent && sent.body));
}

// ── probe outcome classification ───────────────────────────────────────────
// `upstream._outcome_of` distinguishes eleven refusals and the route returns both `outcome`
// and `reason`. The card kept only `result.ok`, so every refusal rendered as the same
// "failed" pill while the remedies differ: wait, add credit, re-login, rewrite the prompt.
const outRoot2 = new Node('div');
const outStatus = JSON.parse(JSON.stringify(STATUS));
outStatus.web.pool.memberAccountIds = ['a1'];
outStatus.accounts = [{ id: 'a1', nickname: 'Acct', uid: 'u1', active: true }];
outStatus.web.poolAccounts = [{ id: 'a1', excludedBy: null, canCheckin: true }];
const outCtx2 = {
  rest: async (path) => {
    if (path.startsWith('/status')) return outStatus;
    if (path === '/accounts/health') return { ok: true, rejected: [], signed_out: false, unknown: [] };
    if (path === '/probe') {
      return { ok: false, outcome: 'out-of-credit', reason: '额度用尽（14018）', status: 429 };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(outRoot2, { ctx: outCtx2, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 150));

const perRowProbe = outRoot2.findAll((n) => n.tagName === 'BUTTON'
  && n.textContent.trim() === '探测')[0];
check('the per-row probe button exists', Boolean(perRowProbe),
  `buttons=${outRoot2.findAll(n => n.tagName === 'BUTTON').length}`);
if (perRowProbe && perRowProbe.listeners.click) {
  perRowProbe.listeners.click();
  await new Promise((done) => setTimeout(done, 200));
  const text = outRoot2.textContent || '';
  // The classification must reach the DOM, not just the tooltip.
  check('the refusal reason is shown, not a bare "failed"',
    text.includes('额度用尽'), text.slice(0, 240));
  const pill = outRoot2.findAll((n) => (n.className || '').indexOf('dsm-workbuddy-probe-') >= 0
    && (n.className || '').indexOf('out-of-credit') >= 0)[0];
  check('the pill carries the outcome class', Boolean(pill), 'no outcome class');
}

// ── the account pool, as the screenshot shows it ────────────────────────────
// 兑换 / 点亮 had routes in growth_api from the day it landed and no button anywhere, so a
// claimable benefit could only be taken from the upstream's own app. The device tier and the
// select-all verbs are asserted for the same reason: they are what the pool page IS.
const poolRoot = new Node('div');
const poolCalls = [];
const poolStatus = JSON.parse(JSON.stringify(STATUS));
poolStatus.web.pool.memberAccountIds = ['a1'];
poolStatus.web.pool.ghostMembers = [{ id: 'gone_1', name: 'ghost-test-name' }];
const poolCtx = {
  rest: async (path, opts) => {
    poolCalls.push({ path, body: opts && opts.body });
    if (path.startsWith('/status')) return poolStatus;
    if (path === '/device-profile') return { ok: true, mode: 'virtual' };
    if (path === '/growth/redeem') {
      return { ok: true, rows: [{ id: 'a1', name: 'TestAccount', status: 'ok', message: '兑换 3 天' }] };
    }
    if (path === '/growth/activity') {
      return { ok: true, rows: [{ id: 'a1', name: 'TestAccount', status: 'ok', message: '已点亮' }] };
    }
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(poolRoot, { ctx: poolCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 140));

const buttonsLabelled = (label) => poolRoot.findAll(
  (n) => n.tagName === 'BUTTON' && n.textContent.trim() === label);
check('本池包含的账号 is the pool head', poolRoot.textContent.includes('本池包含的账号'),
  poolRoot.textContent.slice(0, 120));
check('the selected count is shown', /已选 \d+ \/ \d+/.test(poolRoot.textContent),
  (poolRoot.textContent.match(/已选[^全]*/) || [''])[0]);
check('全选 is offered', buttonsLabelled('全选').length === 1);
check('全不选 is offered', buttonsLabelled('全不选').length === 1);
check('兑换勾选的账号 is offered', buttonsLabelled('兑换勾选的账号').length === 1,
  poolRoot.findAll((n) => n.tagName === 'BUTTON').map((b) => b.textContent).join('|'));
check('点亮勾选的账号 is offered', buttonsLabelled('点亮勾选的账号').length === 1);

// ── 删除 removes the row, and only a save commits it ───────────────────────
// Reported as "pointing 删除 does nothing", then after the first fix, "it disappears and
// comes back when I save". Both came from the same place: the panel removed the row from
// its DRAFT, so 保存 re-read the backend and got the account handed straight back.
//
// This block mounts its OWN card and its own fixture. Sharing `poolRoot` meant hiding an
// account here shrank the list the later 全选 / 设备头 assertions read, so they failed on
// counts that had nothing to do with them.
const delStatus = JSON.parse(JSON.stringify(STATUS));
delStatus.web.pool.memberAccountIds = ['a1', 'a2'];
delStatus.web.pool.ghostMembers = [];
const delRoot = new Node('div');
const delCalls = [];
const delCtx = {
  hidden: new Set(),
  rest: async (path, opts) => {
    delCalls.push({ path, body: opts && opts.body });
    if (path === '/accounts/hide' && opts && opts.body && opts.body.account_id) {
      delCtx.hidden.add(String(opts.body.account_id));
    }
    if (path.startsWith('/status')) {
      // The backend drops hidden accounts from its projection. The fixture must do the
      // same, or this asserts against a shape the server never sends and the check passes
      // while the real panel resurrects the row.
      const view = JSON.parse(JSON.stringify(delStatus));
      view.accounts = view.accounts.filter((row) => !delCtx.hidden.has(String(row.id)));
      return view;
    }
    if (path === '/device-profile') return { ok: true, mode: 'virtual' };
    if (path === '/benefits') return { ok: true, accounts: [] };
    return { ok: true };
  },
  on: () => () => {},
  t: (key) => key,
};
card.mountCard(delRoot, { ctx: delCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 140));

const delRowCount = () => delRoot.byClass('dsm-workbuddy-pool-row')
  .filter((node) => !/pool-row-head/.test(node.className || '')).length;
const delButtons = () => delRoot.findAll((n) => n.tagName === 'BUTTON');
const delBtnByText = (re) => delButtons().filter((b) => re.test(b.textContent.trim()))[0];

const rowsBeforeDelete = delRowCount();
const deleteBtn = delButtons().filter((n) => /删除/.test(n.textContent)
  || /删除/.test(n.attributes.title || ''))[0];
check('a 删除 button is offered on an account row', Boolean(deleteBtn),
  delButtons().map((b) => b.textContent).join('|').slice(0, 200));

if (deleteBtn && deleteBtn.listeners.click) {
  delCalls.length = 0;
  deleteBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 120));

  check('删除 removes the row immediately', delRowCount() === rowsBeforeDelete - 1,
    `before=${rowsBeforeDelete} after=${delRowCount()}`);
  check('删除 writes NOTHING until 保存',
    !delCalls.some((c) => c.path === '/accounts/hide'),
    JSON.stringify(delCalls.map((c) => c.path)));
  check('删除 raises the save bar',
    /保存|Save/.test(delRoot.textContent) && /放弃修改|Discard/.test(delRoot.textContent),
    delRoot.textContent.slice(-160));

  // The save must survive the reload, not just the click. This is the step whose absence
  // let the row come back: the write posted, the panel re-read, and the row returned.
  const saveBtn = delBtnByText(/^保存$|^Save$/);
  check('a 保存 button is offered once 删除 dirtied the draft', Boolean(saveBtn),
    delButtons().map((b) => b.textContent).join('|').slice(0, 200));
  if (saveBtn && saveBtn.listeners.click) {
    delCalls.length = 0;
    saveBtn.listeners.click();
    await new Promise((done) => setTimeout(done, 200));

    check('保存 posts the hide', delCalls.some((c) => c.path === '/accounts/hide'),
      JSON.stringify(delCalls.map((c) => c.path)));
    const hideCall = delCalls.filter((c) => c.path === '/accounts/hide').pop();
    check('the hide body carries a region', Boolean(hideCall && hideCall.body && hideCall.body.region),
      JSON.stringify(hideCall && hideCall.body));
    check('the row STAYS gone after 保存 re-reads the backend',
      delRowCount() === rowsBeforeDelete - 1,
      `before=${rowsBeforeDelete} afterSave=${delRowCount()}`);
    check('the save bar closes after a successful 保存',
      !/放弃修改|Discard/.test(delRoot.textContent), delRoot.textContent.slice(-160));
  }
}

// 放弃修改 must undo a 删除 that was never saved, or the user has no way back.
card.mountCard(delRoot, { ctx: delCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 140));
delCtx.hidden.clear();
const rowsBeforeDiscard = delRowCount();
const delBtn2 = delButtons().filter((n) => /删除/.test(n.textContent)
  || /删除/.test(n.attributes.title || ''))[0];
if (delBtn2 && delBtn2.listeners.click) {
  delBtn2.listeners.click();
  await new Promise((done) => setTimeout(done, 120));
  const discardBtn = delBtnByText(/放弃修改|Discard/);
  check('放弃修改 is offered while a 删除 is unsaved', Boolean(discardBtn),
    delButtons().map((b) => b.textContent).join('|').slice(0, 200));
  if (discardBtn && discardBtn.listeners.click) {
    discardBtn.listeners.click();
    await new Promise((done) => setTimeout(done, 140));
    check('放弃修改 puts the row back', delRowCount() === rowsBeforeDiscard,
      `before=${rowsBeforeDiscard} restored=${delRowCount()}`);
  }
}

// Select-all must move the DRAFT, not the store: one button commits the selection.
const selectAllBtn = buttonsLabelled('全选')[0];
if (selectAllBtn && selectAllBtn.listeners.click) {
  poolCalls.length = 0;
  selectAllBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 80));
  check('全选 does not post a save', !poolCalls.some((c) => c.path === '/pool/members'),
    JSON.stringify(poolCalls.map((c) => c.path)));
  check('全选 fills the draft', /已选 2 \/ 2/.test(poolRoot.textContent),
    (poolRoot.textContent.match(/已选[^全]*/) || [''])[0]);
}

// 设备头 is a pool-wide tier, so it renders above the table with both options.
const tierVirtualBtn = buttonsLabelled('虚拟值')[0];
const tierRealBtn = buttonsLabelled('真实值')[0];
check('设备头 offers 虚拟值 and 真实值', Boolean(tierVirtualBtn && tierRealBtn));
check('the stored tier is marked',
  Boolean(tierVirtualBtn && tierVirtualBtn.attributes['aria-pressed'] === 'true'),
  JSON.stringify((tierVirtualBtn || {}).attributes));
if (tierRealBtn && tierRealBtn.listeners.click) {
  poolCalls.length = 0;
  tierRealBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 120));
  const posted = poolCalls.filter((c) => c.path === '/device-profile').pop();
  check('switching the tier posts immediately (no draft)',
    Boolean(posted && posted.body && posted.body.kind === 'mode' && posted.body.mode === 'real'),
    JSON.stringify(posted && posted.body));
}

// A ghost member is offered a per-name ✕ so the user knows WHICH sign-in to redo.
const ghostRemove = poolRoot.findAll((n) => n.tagName === 'BUTTON'
  && /ghost-test-name/.test(n.textContent))[0];
check('a ghost member has its own remove button', Boolean(ghostRemove),
  poolRoot.textContent.slice(0, 200));

// 兑换 posts to the growth route (not /pool/batch: a redeem answers in one reply).
const redeemBtn = buttonsLabelled('兑换勾选的账号')[0];
if (redeemBtn && redeemBtn.listeners.click) {
  poolCalls.length = 0;
  redeemBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 150));
  const sent = poolCalls.filter((c) => c.path === '/growth/redeem').pop();
  check('兑换 posts the checked ids', Boolean(sent && sent.body && sent.body.ids),
    JSON.stringify(sent && sent.body));
  check('兑换 does not poll a batch id it never minted',
    !poolCalls.some((c) => c.path.startsWith('/pool/batch/')),
    JSON.stringify(poolCalls.map((c) => c.path)));
}

// ── the accounts panel is not a navigation surface ─────────────────────────
// This panel once carried a 打开插件设置 button at the end of its login/export/import row.
// A navigation link wedged between two file operations reads as a fourth account action
// ("导出账号 / 导入账号 / 打开插件设置?") and users asked what it had to do with importing.
// The tab strip above already reaches every tab, so the button is gone — and the
// assertion that used to drive it now pins its ABSENCE.
const navRoot = new Node('div');
const navStatus = JSON.parse(JSON.stringify(STATUS));
const navCtx = {
  rest: async (path) => {
    if (path.startsWith('/status')) return navStatus;
    if (path === '/accounts/health') return { ok: true, rejected: [], signed_out: false, unknown: [] };
    if (path === '/device') return deviceFixture;
    if (path === '/regions') return { ok: true, regions: [] };
    return { ok: true };
  },
};
card.mountCard(navRoot, { ctx: navCtx, locale: 'zh', initialPanel: 'accounts' });
await new Promise((done) => setTimeout(done, 140));

// It is absent, and the row still holds exactly the three account actions.
const navButtons = navRoot.findAll((n) => n.tagName === 'BUTTON');
const navLabels = navButtons.map((b) => (b.textContent || '').trim());
check('the accounts panel offers no settings shortcut',
  !navLabels.some((label) => label.indexOf('插件设置') >= 0),
  `buttons=${navLabels.join('|')}`);
check('the accounts action row is only account actions',
  ['扫码登录', '导出账号', '导入账号'].every((label) => navLabels.includes(label)),
  `buttons=${navLabels.join('|')}`);


// ── credit formatting ─────────────────────────────────────
// Credits are WHOLE UNITS and grouping is pinned. A fractional balance is not spendable, and a
// locale-derived separator makes two users read DIFFERENT numbers for the same total.
{
  const src = readFileSync(new URL('./card.js', import.meta.url), 'utf8');
  const m = src.match(/function fmtNumber[\s\S]*?\nfunction fmtCredits[\s\S]*?\n}/);
  check('the credit formatters exist', Boolean(m), 'fmtNumber/fmtCredits not found');
  if (m) {
    // A module-scoped eval cannot declare bindings that escape it; build functions instead.
    const factory = new Function(m[0] + '; return { fmtNumber, fmtCredits };');
    const { fmtNumber, fmtCredits } = factory();
    check('a fractional balance is floored', fmtCredits(2196.61) === '2,196', fmtCredits(2196.61));
    check('grouping is pinned, not locale-derived',
      fmtCredits(1234567) === '1,234,567', fmtCredits(1234567));
    check('a speed keeps its decimal', fmtNumber(1.44, 1) === '1.4', fmtNumber(1.44, 1));
    check('an unmeasured value is not zero',
      fmtCredits(undefined) === '\u2014', String(fmtCredits(undefined)));
  }
}


// ── excluded-row recovery phrase ──────────────────────
// DSH prints 「被限流 · 约 7 小时后恢复」. The backend sends `retryAtMs` on the row and the card
// names the bucket, so a user reads a wait instead of doing subtraction on a timestamp.
{
  const src = readFileSync(new URL('./card.js', import.meta.url), 'utf8');
  // Slice instead of regex: the source has comment blocks between functions, and a regex written
  // through a shell kept arriving with doubled backslashes.
  const startAt = src.indexOf('function fmtRecovery');
  const clockAt = src.indexOf('function fmtClock', startAt);
  const m = startAt >= 0 && clockAt > startAt ? [src.slice(startAt, clockAt)] : null;
  check('the recovery formatter exists', Boolean(m), 'fmtRecovery not found');
  if (m) {
    const factory = new Function(m[0] + '; return { fmtRecovery };');
    const { fmtRecovery } = factory();
    const words = { imminent: 'any moment now', minutes: 'in about {count} min',
      hours: 'in about {count} h', days: 'in about {count} d' };
    const soon = Date.now() + 30 * 1000;
    const hours = Date.now() + 7 * 3600 * 1000;
    const days = Date.now() + 3 * 86400 * 1000;
    check('a short wait reads as imminent',
      fmtRecovery(soon, { recovers: words }) === 'any moment now',
      fmtRecovery(soon, { recovers: words }));
    check('seven hours reads in hours',
      fmtRecovery(hours, { recovers: words }) === 'in about 7 h',
      fmtRecovery(hours, { recovers: words }));
    check('three days reads in days',
      fmtRecovery(days, { recovers: words }) === 'in about 3 d',
      fmtRecovery(days, { recovers: words }));
    // An expired cooldown is not a countdown.
    check('an elapsed cooldown renders nothing',
      fmtRecovery(Date.now() - 1000, { recovers: words }) === '',
      fmtRecovery(Date.now() - 1000, { recovers: words }));
    check('an absent instant renders nothing',
      fmtRecovery(undefined, { recovers: words }) === '', String(fmtRecovery(undefined, {})));
  }
  // And the row merge must forward the instant, or the cell can never see it.
  check('the row carries retryAtMs', src.includes('retryAtMs: detail.retryAtMs'),
    'the merge drops retryAtMs');
}

// ── the JSX-runtime descriptor shape ───────────────────────────────────────
// The ported upstream components build their trees with `jsx`/`jsxs` from
// `react/jsx-runtime`, which put children in `props.children` and leave the
// descriptor with no `children` key at all. The renderer used to read only
// `descriptor.children`, so the first ported component that rendered threw
// "Cannot read properties of undefined (reading 'forEach')" and the live log
// carried it 1,659 times. Rendering one such descriptor is the only proof.
{
  const cardModule = await import(pathToFileURL(resolve(stage, 'react-lite.js')).href);
  const jsxRoot = new Node('div');
  // A component that uses a hook, so the hook-slot path is exercised too.
  const Counter = ({ label }) => {
    const [value] = cardModule.useState(7);
    return { type: 'span', props: { className: 'probe-value' }, children: [`${label}${value}`] };
  };
  cardModule.mount(jsxRoot, () => ({
    type: 'div',
    props: {
      className: 'probe-root',
      children: [
        { type: 'span', props: { className: 'probe-plain', children: 'a' }, children: undefined },
        { type: Counter, props: { label: 'n=' }, children: undefined },
        // No children at all — the shape that used to throw.
        { type: 'div', props: { className: 'probe-empty' }, children: undefined },
      ],
    },
  }));
  const plain = jsxRoot.byClass('probe-plain')[0];
  check('a props.children descriptor renders its text',
    Boolean(plain) && plain.textContent === 'a',
    plain ? `got "${plain.textContent}"` : 'the node never rendered');
  const empty = jsxRoot.byClass('probe-empty')[0];
  check('a descriptor with no children renders as an empty node',
    Boolean(empty) && empty.textContent === '',
    empty ? `got "${empty.textContent}"` : 'the node never rendered');
  const counter = jsxRoot.byClass('probe-value')[0];
  check('a props.children component keeps its own hook state',
    Boolean(counter) && counter.textContent === 'n=7',
    counter ? `got "${counter.textContent}"` : 'the component never rendered');
}

// ── paneOnly: the side pane shows the pool and nothing else ────────────────
// The pane is a narrow column beside the chat. It used to mount the whole card — title
// bar, refresh, three region buttons, the region cards, the poll-interval row and eight
// tabs — which pushed the account table below the fold and offered tabs whose panels have
// nowhere to open. `paneOnly` must keep the pool and drop the navigation.
{
  const paneRoot = new Node('div');
  card.mountCard(paneRoot, { ctx: batchCtx, locale: 'zh', paneOnly: true });
  await new Promise((done) => setTimeout(done, 120));

  check('pane renders the account pool', Boolean(paneRoot.byClass('dsm-workbuddy-pool').length),
    `pool=${paneRoot.byClass('dsm-workbuddy-pool').length}`);
  check('pane shows the pool heading', paneRoot.textContent.includes('本池包含的账号'),
    paneRoot.textContent.slice(0, 120));
  check('pane renders no tab strip', paneRoot.byClass('dsm-workbuddy-panels').length === 0,
    `panels=${paneRoot.byClass('dsm-workbuddy-panels').length}`);
  check('pane renders no page title bar', paneRoot.byClass('dsm-workbuddy-page-head').length === 0,
    `heads=${paneRoot.byClass('dsm-workbuddy-page-head').length}`);
  check('pane renders no region switch', paneRoot.byClass('dsm-workbuddy-region-switch').length === 0,
    `switches=${paneRoot.byClass('dsm-workbuddy-region-switch').length}`);
  check('pane renders no refresh button',
    !paneRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '刷新').length,
    'a refresh button is still there');
  // A shortcut into a tab that is not rendered is a dead button: the handlers are absent, so
  // the controls must be too.
  check('pane offers no settings shortcut',
    !paneRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.indexOf('插件设置') >= 0).length,
    'the settings shortcut is still there');
  // These used to be dead shortcuts into a tab the pane does not render. They are real
  // controls now — export writes a JSON file, import reads one — so the assertion flips from
  // "must not exist" to "must exist AND be wired".
  const exportBtn = paneRoot.findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.trim() === '导出账号')[0];
  const importBtn = paneRoot.findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.trim() === '导入账号')[0];
  check('pane offers a wired export button',
    Boolean(exportBtn) && typeof exportBtn.listeners.click === 'function',
    'export button missing or unwired');
  check('pane offers a wired import button',
    Boolean(importBtn) && typeof importBtn.listeners.click === 'function',
    'import button missing or unwired');
  // The QR is the whole point of 扫码登录. Assert on the encoder's real output rather than on
  // the presence of an <svg>, because an empty or malformed path renders as a plausible-looking
  // blank box.
  const qrFiles = await import(pathToFileURL(resolve(HERE, 'qr.js')).href);
  const qrSample = qrFiles.qrPath('https://example.test/auth/abc');
  check('the login QR encodes to a real module path',
    String(qrSample.path).length > 0 && String(qrSample.path).startsWith('M'),
    `got ${JSON.stringify(String(qrSample.path).slice(0, 40))}`);
  check('the login QR carries a quiet zone around the symbol',
    qrSample.extent >= 29 + 8, `extent ${qrSample.extent}`);
  check('the login QR grows with a longer payload',
    qrFiles.qrPath('x'.repeat(180)).extent > qrSample.extent,
    'a longer URL did not need a bigger symbol');
  // An empty `orderAccountIds` used to make every arrow a silent no-op: `indexOf` returned -1
  // and the handler bailed. The fallback has to be the on-screen order, so assert that a move
  // against an empty saved order still produces a request rather than a dead click.
  const statusSource = readFileSync(resolve(HERE, 'card.js'), 'utf8');
  check('manual move falls back to the rendered order',
    /savedOrder\.length\s*\?\s*savedOrder\s*:\s*onScreen/.test(statusSource),
    'moveMember no longer seeds from the on-screen order');
  check('export writes a Blob download, not a tab switch',
    /new Blob\(\[result\.json\]/.test(statusSource) && /link\.download\s*=/.test(statusSource),
    'export does not build a downloadable file');
  check('import reads a picked file',
    /input\.type\s*=\s*'file'/.test(statusSource) && /file\.text\(\)/.test(statusSource),
    'import does not open a file picker');
  check('export scopes to the selected accounts',
    /accountIds:\s*ids/.test(statusSource), 'export ignores the selection');
  check('export revokes the object URL',
    /URL\.revokeObjectURL/.test(statusSource),
    'the blob URL leaks — the payload holds live tokens');
  check('pane keeps 扫码登录', Boolean(paneRoot.findAll((n) => n.tagName === 'BUTTON'
    && n.textContent.indexOf('登录') >= 0).length), 'the login button is gone');
  // The pool's own verbs must survive: dropping navigation must not drop the work.
  check('pane keeps the batch verbs', ['签到勾选的账号', '兑换勾选的账号', '点亮勾选的账号', '测试勾选的账号']
    .every((label) => paneRoot.findAll((n) => n.tagName === 'BUTTON'
      && n.textContent.trim() === label).length), 'a batch verb is missing');
  check('pane keeps the account table', paneRoot.byClass('dsm-workbuddy-pool-row').length >= 3,
    `rows=${paneRoot.byClass('dsm-workbuddy-pool-row').length}`);
  check('pane keeps the device tier control', paneRoot.textContent.includes('设备头')
    && paneRoot.textContent.includes('虚拟值'), 'the device tier row is missing');

  // The sign-in dialog, driven for real: click 扫码登录, let the mock reply, then read
  // what a user would see. This is the check the old code would have failed twice —
  // `loginPoll.current.stop()` threw inside the handler, so the poll never started AND
  // no dialog was drawn; and even when it drew, the URL had no clock next to it.
  {
    const loginRoot = new Node('div');
    const calls = [];
    const loginCtx = {
      ...batchCtx,
      rest: async (path, options) => {
        calls.push(path);
        if (path === '/accounts/login') {
          return { ok: true, id: 'job-1', status: 'pending', expires_in: 600,
                   auth_url: 'https://www.codebuddy.cn/login?platform=workbuddy&state=deadbeef-1234' };
        }
        if (path === '/accounts/login/job-1') return { ok: true, status: 'pending' };
        return batchCtx.rest(path, options);
      },
    };
    card.mountCard(loginRoot, { ctx: loginCtx, locale: 'zh', paneOnly: true });
    await new Promise((done) => setTimeout(done, 80));
    const startBtn = loginRoot.findAll((n) => n.tagName === 'BUTTON'
      && n.textContent.trim() === '扫码登录')[0];
    check('the pool offers 扫码登录', Boolean(startBtn), 'login button missing');
    if (startBtn && startBtn.listeners.click) {
      startBtn.listeners.click();
      await new Promise((done) => setTimeout(done, 120));
      // Wait past the first poll tick (3s in the component). The old code threw BEFORE
      // `stop.timer = setTimeout(...)`, so this request was never made — the dialog drew,
      // the counter ticked, and the account could never arrive. Asserting the poll ran is
      // what separates "looks alive" from "is alive".
      await new Promise((done) => setTimeout(done, 3400));
      const afterPoll = loginRoot.textContent || '';
      check('the dialog polls the job it created',
        calls.includes('/accounts/login/job-1'),
        `calls=${calls.join(',')}`);
      // The old throw landed here: the note held a raw TypeError instead of the opened line.
      check('the dialog names the opened state', afterPoll.includes('已打开，等待你完成登录'),
        afterPoll.slice(0, 200));
      check('sign-in renders the dialog, not just a link',
        Boolean(loginRoot.byClass('dsm-workbuddy-login-dialog').length),
        `dialog nodes=${loginRoot.byClass('dsm-workbuddy-login-dialog').length}`);
      check('the dialog shows the authorization URL',
        afterPoll.includes('codebuddy.cn/login'), 'the URL is not on screen');
      // The clock is the whole reason for the dialog.
      check('the dialog counts elapsed seconds', /等待登录完成…（\d+ 秒）/.test(afterPoll),
        `no live counter in: ${afterPoll.slice(0, 240)}`);
      check('the dialog states the expiry in minutes', /登录窗口约 \d+ 分钟后过期/.test(afterPoll),
        'the expiry note is missing');
      check('the dialog offers copy / reopen / cancel',
        ['复制链接', '重新打开页面', '取消'].every((label) => loginRoot.findAll(
          (n) => n.tagName === 'BUTTON' && n.textContent.trim() === label).length),
        `buttons=${loginRoot.findAll((n) => n.tagName === 'BUTTON').map((b) => b.textContent).join('|')}`);
      // Cancel must actually tear the dialog down — a dialog you cannot dismiss is a wall.
      const cancelBtn = loginRoot.findAll((n) => n.tagName === 'BUTTON'
        && n.textContent.trim() === '取消')[0];
      if (cancelBtn && cancelBtn.listeners.click) {
        cancelBtn.listeners.click();
        await new Promise((done) => setTimeout(done, 60));
        check('cancelling closes the dialog',
          !loginRoot.byClass('dsm-workbuddy-login-dialog').length,
          'the dialog survived 取消');
        check('cancelling stops the job poll',
          !(loginRoot.textContent || '').includes('等待登录完成'),
          'the poll kept running after 取消');
      }
    }
  }

  // ── the international channel signs in on a web page, not by scanning ───────
  // Both channels used to share the label 扫码登录 and the QR block. Only CN actually has a
  // code to scan: the global `/login?platform=workbuddy&state=…` is a web page where you type
  // a password, so the QR encoded a URL whose scan proves nothing to the poll waiting on this
  // machine. Upstream splits exactly these strings (`row.oauthStartGlobal` = 网页登录) and
  // OAuthSignIn.tsx has no QR branch at all for that region.
  {
    const glRoot = new Node('div');
    const glStatus = JSON.parse(JSON.stringify(batchStatus));
    // The card reads the login backend from the pool block; this is what the backend reports
    // after a global credential is present.
    if (glStatus.web && glStatus.web.pool) glStatus.web.pool.loginBackend = 'global';
    const glCtx = {
      ...batchCtx,
      rest: async (path, options) => {
        if (path.startsWith('/status')) return glStatus;
        if (path === '/accounts/login') {
          return { ok: true, id: 'job-gl', status: 'pending', expires_in: 600,
                   auth_url: 'https://www.workbuddy.ai/login?platform=workbuddy&state=cafe-9876' };
        }
        if (path === '/accounts/login/job-gl') return { ok: true, status: 'pending' };
        return batchCtx.rest(path, options);
      },
    };
    card.mountCard(glRoot, { ctx: glCtx, locale: 'zh', paneOnly: true });
    await new Promise((done) => setTimeout(done, 80));
    const glBtns = glRoot.findAll((n) => n.tagName === 'BUTTON').map((b) => b.textContent.trim());
    check('a global account offers 网页登录, not 扫码登录',
      glBtns.includes('网页登录') && !glBtns.includes('扫码登录'),
      `buttons=${glBtns.join('|')}`);

    const glStart = glRoot.findAll((n) => n.tagName === 'BUTTON'
      && n.textContent.trim() === '网页登录')[0];
    if (glStart && glStart.listeners.click) {
      glStart.listeners.click();
      await new Promise((done) => setTimeout(done, 140));
      const glAfter = glRoot.textContent || '';
      check('the global dialog still shows the URL to open',
        glAfter.includes('workbuddy.ai/login'), 'the URL is not on screen');
      // The decisive one: no QR for a channel that has nothing to scan.
      check('the global dialog draws no QR code',
        !glRoot.byClass('dsm-workbuddy-login-qr').length,
        `qr nodes=${glRoot.byClass('dsm-workbuddy-login-qr').length}`);
      check('the global dialog says there is nothing to scan',
        glAfter.includes('没有二维码可扫'), glAfter.slice(0, 240));
    }
  }

  // 积分包明细 belongs to the credits panel, not the pool. It used to render a per-package
  // table here, which answered a different question (how much of each package is left and when
  // it lapses) and pushed the account table further down a 560px column. The pool keeps the
  // balance total; the package ledger is gone. Fixture carries live packages on purpose — an
  // empty list would pass this check without proving anything.
  {
    const pkgStatus = JSON.parse(JSON.stringify(batchStatus));
    pkgStatus.credits = {
      totalRemaining: 1000,
      packages: [
        { packageName: '月包 A', remain: 300, expiresAtMs: Date.now() + 86400000, monthly: true },
        { packageName: '月包 B', remain: 700, expiresAtMs: Date.now() + 172800000, monthly: false },
      ],
    };
    const pkgCtx = {
      rest: async (path) => {
        if (path.startsWith('/status')) return pkgStatus;
        if (path === '/device') return deviceFixture;
        if (path === '/regions') return { ok: true, regions: [] };
        return { ok: true };
      },
    };
    const pkgRoot = new Node('div');
    card.mountCard(pkgRoot, { ctx: pkgCtx, locale: 'zh', paneOnly: true });
    await new Promise((r) => setTimeout(r, 100));
    const text = pkgRoot.textContent;
    check('the pool carries no 积分包明细 table', !text.includes('积分包明细'),
      'the package ledger is still rendered');
    check('the pool carries no 积分包 count line', !text.includes('积分包：'),
      'the package count line is still rendered');
    check('the package names are not rendered', !text.includes('月包 A') && !text.includes('月包 B'),
      'package rows are still rendered');
    check('the balance total survives', text.includes('总余额'), 'the balance summary went missing');
  }

  // The confirmation for a batch verb must be visible where the click happened. 活动记录 sits
  // at the very bottom of a 560px column — more than 1600px below these buttons — so a working
  // button still reads as dead if its only feedback renders two screens away.
  {
    // A ctx whose /accounts/refresh answers the way the real route does: before/after/added,
    // and NO `count` — the shape that used to log “0 个可用” after a successful scan.
    const rescanCtx = {
      rest: async (path, opts) => {
        if (path.startsWith('/status')) return batchStatus;
        if (path === '/accounts/refresh' && opts && opts.method === 'POST') {
          return { ok: true, before: 4, after: 4, added: 0, detail: {}, region: 'all' };
        }
        if (path === '/device') return deviceFixture;
        if (path === '/regions') return { ok: true, regions: [] };
        return { ok: true };
      },
    };
    const rescanRoot = new Node('div');
    card.mountCard(rescanRoot, { ctx: rescanCtx, locale: 'zh', paneOnly: true });
    await new Promise((r) => setTimeout(r, 100));

    const before = rescanRoot.byClass('dsm-workbuddy-pool-echo').length;
    check('no echo before anything runs', before === 0, `echo already present: ${before}`);

    const rescanBtn = rescanRoot.findAll((n) => n.tagName === 'BUTTON'
      && n.textContent.trim() === '重新检测账号')[0];
    check('the rescan verb exists', Boolean(rescanBtn), 'no 重新检测账号 button');
    if (rescanBtn) {
      // react-lite stores the handler directly; the batch block above calls it as a function.
      const fire = typeof rescanBtn.listeners.click === 'function'
        ? rescanBtn.listeners.click
        : (rescanBtn.listeners.click || [])[0];
      fire({ preventDefault() {}, stopPropagation() {} });
      await new Promise((r) => setTimeout(r, 150));
      const echoes = rescanRoot.byClass('dsm-workbuddy-pool-echo');
      check('a finished verb echoes beside the buttons', echoes.length === 1,
        `echoes=${echoes.length}`);
      const text = echoes.map((n) => n.textContent).join(' ');
      // It must report the accounts that ARE available, not "0" — reading `count` (which the
      // route never sends) made every successful scan log “0 个可用”.
      check('the echo reports the real availability', /4 个可用/.test(text), `echo said: ${text}`);
      check('the echo carries a tone for styling', /pool-echo-ok/.test(echoes[0].className),
        `class=${echoes[0].className}`);
    }
  }
}

// ── models are per region ──────────────────────────────────────────────────
// CN and GLOBAL are separate catalogs, so the models panel must ask for exactly
// one of them. With "all regions" selected there is no single catalog to show,
// and the panel has to say so instead of guessing (it used to guess CN).
{
  const perRegionRoot = new Node('div');
  const seen = [];
  const perRegionCtx = {
    rest: async (path) => {
      seen.push(path);
      if (String(path).startsWith('/models/settings')) return { ok: true, models: promoModels };
      if (path === '/status') return STATUS;
      if (path === '/regions') return { ok: true, regions: [{ id: 'cn', label: 'CN' }, { id: 'global', label: 'GLOBAL' }] };
      return { ok: true };
    },
  };
  card.mountCard(perRegionRoot, { ctx: perRegionCtx, locale: 'zh', initialPanel: 'models' });
  await new Promise((done) => setTimeout(done, 80));
  const settingsCalls = seen.filter((p) => String(p).startsWith('/models/settings'));
  check('the models tab asks for one region, never a merge',
    settingsCalls.length > 0 && settingsCalls.every((p) => /[?&]region=(cn|global)/.test(p)),
    JSON.stringify(settingsCalls));
  // With no region chosen the panel explains the choice instead of silently
  // rendering CN rows that look like "everything".
  const hintText = perRegionRoot.textContent || '';
  check('the models tab asks which region when none is chosen',
    hintText.includes('模型目录按地区独立'), hintText.slice(0, 200));

  // With a region chosen the panel renders the real rows. `initialPanel: 'models'` plus a
  // region is the state a user actually reaches after picking one, and it is the only state
  // where the interval row and the three model actions exist at all.
  const chosenRoot = new Node('div');
  // Three models so the three fixture load levels each have a row to land on. The
  // assertion below demands 空闲 + 繁忙 + 拥堵 in one render, which one model cannot
  // show — the earlier fixture had this mismatch and it failed as "badges missing"
  // rather than naming the real cause.
  //
  // The shape is the object `/models/settings` really returns (`id → settings`,
  // built by `model_settings.summary`), NOT a list of rows. `ModelsPanel` iterates
  // `Object.keys(settings.models)`, so an array fixture renders zero rows and every
  // per-row assertion fails for a reason that has nothing to do with the code
  // under test.
  const busyModels = {
    'deepseek-v4-flash': { name: 'DeepSeek V4 Flash', enabled: true, credits: 0.11 },
    'glm-5.3': { name: 'GLM 5.3', enabled: true, credits: 0.2 },
    hy3: { name: 'HY3', enabled: true, credits: 0.3 },
  };
  const chosenCtx = {
    rest: async (path) => {
      if (String(path).startsWith('/models/settings')) return { ok: true, models: busyModels };
      if (String(path).startsWith('/status')) return pollStatus;
      if (String(path).startsWith('/busy')) {
        return {
          ok: true,
          data: [
            { model: 'deepseek-v4-flash', busy_level: 'idle' },
            { model: 'glm-5.3', busy_level: 'busy' },
            { model: 'hy3', busy_level: 'congested' },
          ],
        };
      }
      if (path === '/regions') return { ok: true, regions: [{ id: 'cn', label: 'CN', enabled: true, accounts: 1 }, { id: 'global', label: 'GLOBAL', accounts: 0 }] };
      return { ok: true };
    },
  };
  card.mountCard(chosenRoot, { ctx: chosenCtx, locale: 'zh', initialPanel: 'models', initialRegion: 'cn' });
  // Poll for the load badges rather than waiting a fixed slice: `/busy` is a
  // second round-trip after `/models`, and a fixed timeout either flakes on a
  // loaded machine (the original report) or hides the regression by being long
  // enough to mask a slow render.
  await until(() => chosenRoot.byClass('dsm-workbuddy-model-busy').length > 0);

  // The interval row must be laid out as a wrap-capable pill row, not a bare `pref` whose
  // children butt together — the "can't click it" report was an unstyled container, so the
  // assertion pins the container that makes the pills reachable.
  check('interval pills sit in a laid-out row',
    chosenRoot.byClass('dsm-workbuddy-pref-choices').length >= 1,
    `rows=${chosenRoot.byClass('dsm-workbuddy-pref-choices').length}`);
  check('every interval choice renders as a button',
    (() => {
      const row = chosenRoot.byClass('dsm-workbuddy-pref-choices')[0];
      if (!row) return false;
      const buttons = row.findAll((n) => n.tagName === 'BUTTON');
      return buttons.length === 6 && buttons.every((b) => typeof b.listeners.click === 'function');
    })(), 'interval choices missing or unwired');
  // The model panel's first action is an upstream refresh, not a local re-read: the old button
  // called `load`, so a model that went live upstream could never appear.
  check('models panel offers an upstream refresh',
    chosenRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.indexOf('从 WorkBuddy 刷新') >= 0).length === 1,
    'upstream refresh button missing');
  check('models panel offers test and speed-test on enabled models',
    chosenRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '测试启用模型').length === 1
      && chosenRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '测速启用模型').length === 1,
    'test/speed buttons missing');
  // Load is drawn only from what `/busy` stated. The fixture answers `idle` for one
  // model, `busy` for another and `congested` for a third, so a renderer that hard-coded
  // a level or ignored the response fails here.
  check('model rows draw the measured load level',
    (() => {
      const badges = chosenRoot.byClass('dsm-workbuddy-model-busy');
      if (badges.length === 0) return false;
      // `attributes`, not `attrs`: the node stub stores setAttribute results there.
      const levels = badges.map((b) => (b.attributes || {})['data-level']);
      if (!levels.every((l) => ['idle', 'normal', 'busy', 'congested', 'unavailable', 'unknown'].includes(l))) return false;
      const text = badges.map((b) => b.textContent).join('|');
      return text.indexOf('空闲') >= 0 && text.indexOf('繁忙') >= 0 && text.indexOf('拥堵') >= 0;
    })(), 'load badges missing or not reading busy_level');
  // A load badge must carry its dot, or the level is a word with no colour to scan by.
  check('each load badge carries its colour dot',
    (() => {
      const badges = chosenRoot.byClass('dsm-workbuddy-model-busy');
      return badges.length > 0 && badges.every((b) => b.byClass('dsm-workbuddy-model-busy-dot').length === 1);
    })(), 'load dot missing');
  // A failed probe must say when the model comes back. The backend has always
  // reported `retry_at`/`retry_in_seconds`; the model page used to drop them, so a
  // rate-limited model read as permanently broken.
  const retryRoot = new Node('div');
  const retryCtx = {
    rest: async (path) => {
      if (String(path).startsWith('/models/settings')) {
        return { ok: true, models: [{ id: 'm-retry', name: 'Retry Model', enabled: true, credits: 0.1 }] };
      }
      if (String(path).startsWith('/status')) return pollStatus;
      if (String(path).startsWith('/busy')) return { ok: true, data: [] };
      if (String(path).startsWith('/probe')) {
        return { ok: false, error: 'rate limited', retry_in_seconds: 600, retry_at: null };
      }
      if (path === '/regions') return { ok: true, regions: [{ id: 'cn', label: 'CN', enabled: true, accounts: 1 }] };
      return { ok: true };
    },
  };
  card.mountCard(retryRoot, { ctx: retryCtx, locale: 'zh', initialPanel: 'models', initialRegion: 'cn' });
  await new Promise((done) => setTimeout(done, 90));
  const retryTestBtn = retryRoot.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '测试启用模型')[0];
  if (retryTestBtn && retryTestBtn.listeners.click) retryTestBtn.listeners.click();
  await new Promise((done) => setTimeout(done, 150));
  const retryChips = retryRoot.byClass('dsm-workbuddy-model-probe-retry');
  check('a failed probe renders its recovery time',
    retryChips.length === 1 && /分钟|小时后|约/.test(retryChips[0].textContent),
    `chips=${retryChips.length} text="${retryChips[0] ? retryChips[0].textContent : ''}"`);
  // Load is CN-only by upstream contract. The global gateway has no /busy route, so a
  // global mount that still asked would put a guaranteed 404 on the wire every render.
  const globalAsked = [];
  const globalRoot = new Node('div');
  card.mountCard(globalRoot, {
    ctx: {
      rest: async (path) => {
        globalAsked.push(String(path));
        if (String(path).startsWith('/models/settings')) {
          return { ok: true, models: [{ id: 'g1', name: 'G Model', enabled: true, credits: 1 }] };
        }
        if (String(path).startsWith('/status')) return pollStatus;
        if (path === '/regions') return { ok: true, regions: [{ id: 'global', label: 'GLOBAL', enabled: true, accounts: 1 }] };
        return { ok: true };
      },
    },
    locale: 'zh', initialPanel: 'models', initialRegion: 'global',
  });
  await new Promise((done) => setTimeout(done, 90));
  check('the global region never asks for load',
    !globalAsked.some((p) => p.startsWith('/busy')),
    `asked: ${globalAsked.filter((p) => p.startsWith('/busy')).join(',')}`);
  check('the global region draws no load badge',
    globalRoot.byClass('dsm-workbuddy-model-busy').length === 0,
    `badges=${globalRoot.byClass('dsm-workbuddy-model-busy').length}`);

  // ── the strings upstream ships but the port dropped ───────────────────────
  // `row.tabHint` / `row.tabSwitchHint` / `row.tabSwitchAria` were all translated in
  // `upstream-locales.js` and never rendered, so 国内版/国际版 appeared with no
  // caption and the tick box carried no tooltip. Mapped in `UPSTREAM_FOR`; these
  // assertions are what keeps them mapped.
  const hintRoot = new Node('div');
  await withUpstreamLocales(async () => {
    card.mountCard(hintRoot, {
      ctx: {
        rest: async (path) => {
          if (path === '/regions') {
            return { ok: true, regions: [{ id: 'cn', label: '国内版', enabled: true, accounts: 2, locked: false }] };
          }
          if (String(path).startsWith('/status')) return pollStatus;
          return { ok: true };
        },
      },
      locale: 'zh', initialPanel: 'accounts', initialRegion: 'cn',
    });
    await new Promise((done) => setTimeout(done, 90));
  });
  const hint = hintRoot.byClass('dsm-workbuddy-tab-hint');
  check('the region pair carries upstream\'s explanation line',
    hint.length === 1 && /供应商/.test(hint[0].textContent),
    `hint=${hint.length} text="${hint[0] ? hint[0].textContent.slice(0, 40) : ''}"`);
  const switchBox = hintRoot.findAll((n) => n.attributes && n.attributes.type === 'checkbox')[0];
  check('the region tick box explains what unchecking does',
    Boolean(switchBox && switchBox.attributes.title && /保留/.test(switchBox.attributes.title)),
    `title="${switchBox ? switchBox.attributes.title : ''}"`);
  check('the region tick box is labelled by region',
    Boolean(switchBox && switchBox.attributes['aria-label'] && switchBox.attributes['aria-label'].indexOf('{region}') < 0),
    `aria-label="${switchBox ? switchBox.attributes['aria-label'] : ''}"`);

  // ── the region highlight follows the PICK, not registration ───────────────
  // `enabled` means "this region's provider is registered"; `region === row.id`
  // means "this is the catalog on screen". Painting the active class from
  // `enabled` kept 国内版 lit after picking 国际版 — the reported bug — because CN
  // is the registered one. With BOTH regions registered and GLOBAL picked, the lit
  // label must be GLOBAL and only GLOBAL.
  const bothRoot = new Node('div');
  await withUpstreamLocales(async () => {
    card.mountCard(bothRoot, {
      ctx: {
        rest: async (path) => {
          if (path === '/regions') {
            return {
              ok: true,
              regions: [
                { id: 'cn', label: '国内版', enabled: true, accounts: 2, locked: false },
                { id: 'global', label: '国际版', enabled: true, accounts: 0, locked: false },
              ],
            };
          }
          if (String(path).startsWith('/status')) return pollStatus;
          if (String(path).startsWith('/models/settings')) return { ok: true, models: {} };
          return { ok: true };
        },
      },
      locale: 'zh', initialPanel: 'models', initialRegion: 'global',
    });
    await new Promise((done) => setTimeout(done, 90));
  });
  const lit = bothRoot.byClass('dsm-workbuddy-tab-active')
    .filter((n) => /国内版|国际版/.test(n.textContent));
  check('the lit region label is the one being viewed, not the registered one',
    lit.length === 1 && /国际版/.test(lit[0].textContent),
    `lit=${lit.map((n) => n.textContent.trim()).join(',') || 'none'}`);

  // ── a <select> keeps its chosen value on first paint ──────────────────────
  // react-lite wrote `value` before the <option>s existed; the browser discards it and
  // selects the first entry, so the saved model looked unset. The value is now applied
  // after the children are in.
  const selectRoot = new Node('div');
  const selectCtx = {
    rest: async (path) => {
      if (path === '/regions') return { ok: true, regions: [{ id: 'cn', label: '国内版', enabled: true, accounts: 1 }] };
      if (String(path).startsWith('/status')) {
        return {
          ok: true, region: 'cn',
          accounts: [{ id: 'a1', nickname: 'TestAccount', backend: 'domestic', active: true }],
          web: {
            account: {},
            models: [{ id: 'saved-model', name: 'Saved', enabled: true, credits: 1 }],
            pool: {
              // `targetModelId` is the field the card reads (NOT a nested
              // `modelSettings`): a fixture that invents the shape would pass while
              // the real card still showed the default.
              targetModelId: 'saved-model',
              memberAccountIds: ['a1'],
              effectiveMemberAccountIds: ['a1'],
              hiddenAccounts: [],
              pollIntervalChoices: [0, 300000],
              pollIntervalMs: 300000,
              bodySize: '10000',
            },
            poolAccounts: [{ id: 'a1', excludedBy: null }],
            credits: { totalRemaining: 1000, packages: [] },
            accountCredits: [{ id: 'a1', liveRemaining: 1000, expiringSoon: 0, nearestExpiryMs: null, excludedBy: null }],
            checkin: { todayCheckedIn: true, streakDays: 1, nextStreakDay: 2, claimButtonText: '签到' },
            tps: {}, recovery: {},
          },
        };
      }
      if (String(path).startsWith('/models/settings')) {
        return { ok: true, models: [{ id: 'saved-model', name: 'Saved', enabled: true, credits: 1 }] };
      }
      return { ok: true };
    },
  };
  card.mountCard(selectRoot, { ctx: selectCtx, locale: 'zh', initialPanel: 'accounts', initialRegion: 'cn' });
  await new Promise((done) => setTimeout(done, 120));
  // Open 更多设置 — the target-model <select> lives there, not on the models tab.
  const advanced = selectRoot.findAll((n) => n.tagName === 'DETAILS' || n.tagName === 'SUMMARY')[0]
    || selectRoot.findAll((n) => n.tagName === 'BUTTON' && /更多设置/.test(n.textContent))[0];
  if (advanced && advanced.listeners && advanced.listeners.click) {
    advanced.listeners.click();
    await new Promise((done) => setTimeout(done, 60));
  }
  const selects = selectRoot.findAll((n) => n.tagName === 'SELECT');
  const savedSelect = selects.filter(
    (n) => n.findAll((o) => o.tagName === 'OPTION').some((o) => String(o.attributes.value) === 'saved-model'))[0];
  check('a saved <select> choice survives first paint',
    Boolean(savedSelect && String(savedSelect.value) === 'saved-model'),
    `selects=${selects.length} value="${savedSelect ? savedSelect.value : '(none)'}"`);
}

console.log(`\n--- ${checks - failures}/${checks} assertions passed`);
process.exit(failures ? 1 : 0);
