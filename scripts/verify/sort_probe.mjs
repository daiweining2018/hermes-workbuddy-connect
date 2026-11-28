// 手动排序 / 扫码登录 / 导出导入 的端到端探针。
// 与 pool_preview.html 的关键差别：这里的 ctx 是有状态的——/pool/manual-order 会真的改
// orderMode 并重排，所以能验证「点了手动排序之后界面变成什么样」，而不只是「请求发没发」。
import { copyFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
// 相对本文件解析：仓库已经搬过一次，写死的绝对路径当天就全部失效了。
const srcDir = join(HERE, '..', '..', 'desktop', 'ui');
const dir = mkdtempSync(join(tmpdir(), 'wb-sort-'));

// qr.js 必须一起拷：card.js 里 `import { qrPath }` 指向它，少一个就是 ERR_MODULE_NOT_FOUND。
for (const f of ['card.js', 'react-lite.js', 'qr.js']) {
  copyFileSync(join(srcDir, f), join(dir, f));
}

// ---- 最小 DOM ----
class Node {
  constructor(tag) {
    this.tagName = (tag || 'div').toUpperCase();
    this.children = [];
    this.listeners = {};
    this._class = '';
    this.value = '';
    this.checked = false;
    this.attrs = {};
    this.style = {};
  }
  get className() { return this._class; }
  set className(v) { this._class = String(v || ''); }
  get classList() {
    const self = this;
    return {
      add: (c) => { if (!self._has(c)) self._class = `${self._class} ${c}`.trim(); },
      remove: (c) => { self._class = self._class.split(/\s+/).filter((x) => x !== c).join(' '); },
      contains: (c) => self._has(c),
    };
  }
  _has(c) { return this._class.split(/\s+/).includes(c); }
  get childNodes() { return this.children; }
  appendChild(k) { this.children.push(k); k.parentNode = this; return k; }
  removeChild(k) { this.children = this.children.filter((x) => x !== k); return k; }
  replaceChildren(...kids) {
    this.children = [];
    for (const k of kids) this.appendChild(k);
  }
  setAttribute(n, v) { this.attrs[n] = v; if (n === 'class') this.className = v; }
  getAttribute(n) { return this.attrs[n]; }
  removeAttribute(n) { delete this.attrs[n]; }
  addEventListener(t, fn) { this.listeners[t] = fn; }
  removeEventListener(t) { delete this.listeners[t]; }
  get textContent() {
    const own = this.ownText || '';
    return own + this.children.map((c) => c.textContent || '').join('');
  }
  set textContent(v) { this.children = []; this.ownText = String(v); }
  get offsetHeight() { return 20; }
  get offsetWidth() { return 400; }
  getBoundingClientRect() { return { top: 0, left: 0, width: 400, height: 20, bottom: 20, right: 400 }; }
  focus() {}
  blur() {}
  select() {}
  findAll(pred) {
    const out = [];
    const walk = (n) => {
      if (pred(n)) out.push(n);
      (n.children || []).forEach(walk);
    };
    walk(this);
    return out;
  }
  byClass(c) { return this.findAll((n) => n._has && n._has(c)); }
  querySelectorAll(sel) {
    const cls = sel.replace(/^\./, '');
    return this.byClass(cls);
  }
  querySelector(sel) {
    const list = this.querySelectorAll(sel);
    return list.length ? list[0] : null;
  }
}
class TextNode {
  constructor(t) { this.ownText = String(t); this.children = []; this.tagName = '#text'; }
  get textContent() { return this.ownText; }
}

global.document = {
  createElement: (t) => new Node(t),
  createTextNode: (t) => new TextNode(t),
  body: new Node('body'),
};
global.window = { addEventListener() {}, removeEventListener() {}, innerWidth: 560 };
Object.defineProperty(globalThis, 'navigator', {
  value: { clipboard: { writeText: async () => {} } },
  configurable: true,
});

const card = await import(pathToFileURL(join(dir, 'card.js')).href);

// ---- 有状态的假后端 ----
const ACCOUNTS = ['a1', 'a2', 'a3', 'a4'];
const state = {
  memberAccountIds: [...ACCOUNTS],
  orderMode: 'auto',
  manualOrder: [],
};

function buildStatus() {
  // 手动模式下，poolAccounts 的顺序就是 manualOrder 的顺序——这正是真实后端的行为。
  const ordered = state.orderMode === 'manual' && state.manualOrder.length
    ? state.manualOrder.filter((id) => ACCOUNTS.includes(id)).concat(
        ACCOUNTS.filter((id) => !state.manualOrder.includes(id)))
    : [...ACCOUNTS];
  return {
    ok: true,
    accounts: ordered.map((id, i) => ({
      id,
      name: `账号 ${id}`,
      active: i === 0,
      hasToken: true,
      health: 'ok',
    })),
    web: {
      account: { name: 'TestAccount', id: 'a1' },
      pool: {
        memberAccountIds: [...state.memberAccountIds],
        effectiveMemberAccountIds: [...state.memberAccountIds],
        orderAccountIds: [...state.manualOrder],
        orderMode: state.orderMode,
        targetModelId: 'quick-answer',
        probeInputTokens: 25000,
        hiddenAccounts: [],
        checkinSupported: true,
        ghostMembers: [],
        probes: {},
      },
      poolAccounts: ordered.map((id) => ({ id, excludedBy: null })),
      checkin: { todayCheckedIn: true, streakDays: 37, nextStreakDay: 60 },
      credits: { totalRemaining: 14175, packages: [] },
      accountCredits: ordered.map((id, i) => ({
        id, liveRemaining: 4489 - i * 400, expiringSoon: 0, nearestExpiryMs: null, excludedBy: null,
      })),
      models: [{ id: 'quick-answer', name: 'Hy4 flash', multiplier: '0' }],
      device: {},
    },
  };
}

const requests = [];
const ctx = {
  rest: async (path, opts) => {
    const method = (opts && opts.method) || 'GET';
    requests.push(`${method} ${path}`);
    if (path.startsWith('/status')) return buildStatus();
    if (path === '/pool/manual-order' && method === 'POST') {
      const ids = (opts.body && opts.body.ids) || [];
      if (!ids.length) {
        state.orderMode = 'auto';
        state.manualOrder = [];
      } else {
        state.orderMode = 'manual';
        state.manualOrder = [...ids];
      }
      return { ok: true, orderMode: state.orderMode };
    }
    if (path === '/accounts/login' && method === 'POST') {
      return { ok: true, qr: 'https://example.test/qr/abc', url: 'https://example.test/auth/abc' };
    }
    if (path === '/transfer/export' && method === 'POST') {
      return { ok: true, json: JSON.stringify([{ access_token: 'tok-a1', name: 'TestAccount' }]) };
    }
    if (path === '/transfer/preview' && method === 'POST') {
      return { ok: true, total: 1, accounts: [{ index: 0, hasToken: true, name: 'TestAccount' }] };
    }
    if (path === '/transfer/import' && method === 'POST') {
      return { ok: true, imported: 1, verified: 1 };
    }
    if (path === '/device-profile') return { ok: true, mode: 'auto' };
    if (path === '/regions') return { ok: true, regions: [{ id: 'cn', label: 'CN', accounts: 4, enabled: true, locked: true }] };
    return { ok: true };
  },
};

const root = new Node('div');
card.mountCard(root, { ctx, locale: 'zh', paneOnly: true });
const settle = (ms = 120) => new Promise((r) => setTimeout(r, ms));
await settle(250);

function snapshot(label) {
  const badges = root.byClass('dsm-workbuddy-pool-badge').map((b) => b.textContent.trim());
  const arrows = root.byClass('dsm-workbuddy-pool-move-btn').length;
  const order = root.byClass('dsm-workbuddy-pool-account-name')
    .map((n) => n.textContent.replace(/[↑↓]/g, '').trim());
  const sortOn = root.findAll((n) => n._has && n._has('dsm-workbuddy-pool-sortseg-on'))
    .map((n) => n.textContent.trim());
  console.log(`\n[${label}]`);
  console.log('  行徽标:', JSON.stringify(badges));
  console.log('  ↑↓ 箭头:', arrows);
  console.log('  排序开关当前:', JSON.stringify(sortOn));
  console.log('  账号顺序:', JSON.stringify(order));
  return { badges, arrows, order, sortOn };
}

function clickText(text) {
  const btn = root.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === text)[0];
  if (!btn) return false;
  const fn = typeof btn.listeners.click === 'function' ? btn.listeners.click : null;
  if (fn) fn({ preventDefault() {}, stopPropagation() {} });
  else if (btn.listeners.onClick) btn.listeners.onClick({ preventDefault() {}, stopPropagation() {} });
  return true;
}

const s0 = snapshot('初始：自动排序');

// 1) 切到手动排序
console.log('\n点击「手动排序」...');
console.log('  按钮存在:', clickText('手动排序'));
await settle(300);
const s1 = snapshot('切到手动排序之后');

// 2) 点第一行的 ↓
const downBtns = root.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '↓');
console.log('\n↓ 按钮数:', downBtns.length);
if (downBtns.length) {
  downBtns[0].listeners.click({ preventDefault() {}, stopPropagation() {} });
  await settle(300);
  snapshot('点了第一行 ↓ 之后');
}

// 3) 点第二行的 ↑ —— 必须重新查询：上一次点击会重渲染，旧节点已经脱离树，
//    在它上面触发 click 不会进入任何 React 状态。
const upBtns = root.findAll((n) => n.tagName === 'BUTTON' && n.textContent.trim() === '↑');
console.log('\n↑ 按钮数:', upBtns.length, '（第 1 个应禁用）');
console.log('  第 1 个 disabled:', upBtns[0] && upBtns[0].attrs.disabled !== undefined);
if (upBtns.length > 1) {
  upBtns[1].listeners.click({ preventDefault() {}, stopPropagation() {} });
  await settle(300);
  snapshot('点了第二行 ↑ 之后（应还原成 a1,a2,a3,a4）');
}

// 4) 切回自动排序
console.log('\n点击「自动排序」...');
console.log('  按钮存在:', clickText('自动排序'));
await settle(300);
snapshot('切回自动排序之后');

console.log('\n--- 全部请求 ---');
requests.forEach((r) => console.log('  ', r));
console.log('\n后端最终状态:', JSON.stringify(state));
