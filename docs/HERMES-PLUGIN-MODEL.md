# Hermes 插件系统 —— 完整理解

> 依据：`hermes-agent/website/docs/developer-guide/desktop-plugin-sdk.md`（129.6 KB 官方规范）
> 以及 Hermes 源码树 `hermes-agent/`。

---

## 一、交付模式有三种

| 模式 | 位置 | 谁用 | 构建 |
|---|---|---|---|
| **Disk**（推荐） | `$HERMES_HOME/desktop-plugins/<id>/plugin.js` | 用户、agent | 无，纯 ESM 直接加载 |
| **Unified package** | `$HERMES_HOME/plugins/<id>/desktop/plugin.js` | 同时有后端代码的插件 | 无，同样的磁盘管线 |
| **Bundled** | `apps/desktop/src/plugins/<id>/plugin.tsx` | 随应用发布 | 应用自己的 Vite |

**我们的插件走 Unified package**（`plugins/<id>/desktop/plugin.js`），
同时又复制了一份到 `desktop-plugins/<id>/plugin.js`。

规范说「one id, one file」：两个目录导出同一个 `id`，
**先加载的赢**，后加载的在 Capabilities 行上显示 `duplicate id`。

---

## 二、能力分层（Mental model）

按权限从低到高：

| 层 | 能力 |
|---|---|
| `host.state.*` | 只读视图：当前会话、turn-busy、cwd、网关状态、模型、profile |
| `host.*` 动作 | toast、navigate、tail logs、重启网关、订阅网关事件 |
| `ctx.preview` | 在当前会话的预览页跑 JS（默认关闭，需声明 capability） |
| `host.request` | 网关 JSON-RPC：sessions / config / skills / cron |
| `ctx.rest` / `ctx.socket` | **自己的后端命名空间** `/api/plugins/<id>` |
| `ui.*` | 设计语言：应用真实组件、主题变量、图标、格式化器 |

---

## 三、Contribution areas（可注册的位置）

规范列出的**全部**：

```
PANES_AREA          ROUTES_AREA          SIDEBAR_NAV_AREA
STATUSBAR_AREAS     TITLEBAR_AREAS       WORKSPACE_PAGE_HEADER_AREA
PALETTE_AREA        KEYBINDS_AREA        THEMES_AREA
COMPOSER_AREAS      MODEL_MENU_ROW_AREA  KANBAN_CARD_AREAS
SESSION_ROW_AREAS   SIDEBAR_NAV_PREFS_AREA   APPEARANCE_AREAS
SETTINGS_PLUGINS_AREA
```

### 我们现在只用了 3 个

```
STATUSBAR_AREAS.right   → 右下角积分 chip
PANES_AREA              → 侧栏面板（你截图那个）
PALETTE_AREA            → 命令面板（签到 / 重启）
```

### 关键缺口

| 没用的 | 用途 | 对复刻的意义 |
|---|---|---|
| **ROUTES_AREA** | 在工作区挂**完整页面** | DSH 那种整页卡片能做 |
| **SIDEBAR_NAV_AREA** | 侧边栏入口 | 提供了「点进去看整页」 |
| **COMPOSER_AREAS** | 输入框扩展 | **DSH 那个「WB CN 积分」浮层在这里** |
| SETTINGS_PLUGINS_AREA | 设置页 | 我们用了 `registerSettingsPage` |

---

## 四、官方明确规定：设置不要做成 pane

原文（`### Plugin settings pages`）：

> **Settings → Plugins** is the one home for plugin preferences...
> **Don't build a preferences dialog, pane, or sidebar row for settings.**

正确做法：

```javascript
ctx.registerSettingsPage?.({
  id: 'settings',
  title: 'Weather',
  icon: 'cloud',
  order: 0,
  render: () => jsx(General, {}),
  children: [ { id: 'units', title: 'Units', render: ... } ]
})
```

- 每个插件在设置侧栏有一条，选中后**折叠出子页**
- 用设置原语构建：`ToggleRow`、`ListRow`、`SegmentedControl`、`Select*`
- 用 `ctx.storage` 持久化
- 深链：`/settings?tab=plugins&plugin=<id>&ppage=<sub-page>`

**我们的 pane 里塞满了「服务设置 / 轮询间隔 / 限流冷却」——违反这条。**

---

## 五、Pitfalls（我踩中的）

| # | 规范原文 | 我的情况 |
|---|---|---|
| 1 | JSX 在磁盘插件里不解析，必须用 `jsx()`/`jsxs()` | ✅ 遵守 |
| 2 | **只有三个 specifier 能解析**：`@hermes/plugin-sdk`、`react`、`react/jsx-runtime` | ✅ 只用了后两个 |
| 3 | **绝不硬编码颜色**，用 `var(--ui-*)` | ❌ **违反了**（见下） |
| 4 | 只引用已导入的标识符 | ✅ |
| 5 | 在 handler 里**命令式读状态**（`$atom.get()`），别从渲染闭包读 | 待查 |
| 6 | Canvas pane 要用 `ResizeObserver` | 不适用 |
| 7 | `host.request` 不要快于几秒轮询 | ⚠️ `pollIntervalMs` 默认 5 分钟，OK |
| 8 | **裸全局不被追踪**：`window.setInterval`、`addEventListener`、追加的 `<style>` 在禁用和热重载后存活。要用 `ctx.setTimeout` / `ctx.setInterval` / `ctx.addEventListener` | ⚠️ 我用了 `document.createElement('style')` |
| 9 | **模块求值有 10 秒上限**，顶层 `await` 不收敛就 `import timed out` | ✅ |
| 10 | 一个 id 一个文件，重复会 `duplicate id` | ⚠️ **我们有两个目录** |
| 11 | `ctx.socket` 在 OAuth 远程上是空的，要有轮询兜底 | 不适用 |

### 违反第 3 条的具体位置

```
378: var(--ui-warning,#d19a66)      ← 有 fallback，可接受
402: #f59e0b                        ← 硬编码
439: #c0392b                        ← 硬编码
440: #009273                        ← 硬编码
452: #c0392b                        ← 硬编码
```

### 违反第 8 条

```javascript
const style = document.createElement('style')
document.head.append(style)
ctx.onDispose(() => style.remove())   // 有 onDispose，部分合规
```
样式节点有 `onDispose` 清理，这点没问题。但 `document.head` 是裸全局。

---

## 六、Troubleshooting（官方给的排查法）

| 症状 | 官方建议 |
|---|---|
| 插件不出现 | 确认在 `desktop-plugins/<id>/plugin.js`，**文件夹名 = 导出的 id**；跑 ↻ → Reload desktop plugins；`hermes logs gui -f` |
| `unsupported import` | 只允许那三个 specifier |
| `jsx` 渲染空白 / `ReferenceError` | 标识符没导入 |
| **`ctx.rest` 返回 404** | 确认 `plugins/<id>/dashboard/manifest.json` 有 `"api": "plugin_api.py"`；插件在 `plugins.enabled`；**重启网关**（路由在启动时挂载） |
| `ctx.socket` 不触发 | OAuth 远程上是 no-op |
| 主题切换后颜色不对 | **你硬编码了颜色** |

---

## 七、对我们复刻 DSH 的影响

### DSH 的界面元素 ↔ Hermes 的对应位置

| DSH | Hermes 对应 | 我们现在 |
|---|---|---|
| **`ComposerCredits`**（输入框旁积分浮层） | `COMPOSER_AREAS` | ❌ 完全没用 |
| `WorkBuddyCardBody`（设置面板，两层 tab） | `registerSettingsPage` + children | ⚠️ 用了，但混在 pane 里 |
| 整页视图 | `ROUTES_AREA` + `SIDEBAR_NAV_AREA` | ❌ 没用 |
| 状态栏 | `STATUSBAR_AREAS.right` | ✅ 用了 |
| 侧栏面板 | `PANES_AREA` | ✅ 用了（但塞了设置） |

### 结论

**「100% 复刻 DSH 卡片」在 Hermes 里应该这样做：**

1. **`ComposerCredits` → `COMPOSER_AREAS`**
   这就是你截图左边那个浮层的位置，Hermes 有对应 area。

2. **设置项 → `registerSettingsPage` 的 children**
   「服务设置 / 轮询间隔 / 限流冷却」应该做成语义化的子页
   （如 `general` / `pool` / `models`），不是塞在 pane 底部。

3. **完整卡片 → `ROUTES_AREA` + `SIDEBAR_NAV_AREA`**
   如果要把 DSH 的两层 tab 完整搬过来，这是唯一正确的落点。

4. **pane 应该只做「概览」**
   积分、账号状态、签到按钮。设置移走。

---

## 八、待办（按优先级）

| 优先级 | 事项 | 依据 |
|---|---|---|
| 1 | 移除硬编码颜色（4 处） | Pitfalls #3 |
| 2 | 设置从 pane 移到 `registerSettingsPage` children | settings-pages 节 |
| 3 | `ComposerCredits` 用 `COMPOSER_AREAS` 重建 | 对齐 DSH 最像的部分 |
| 4 | 考虑用 `ROUTES_AREA` 承载完整卡片 | 两层 tab 的正确落点 |
| 5 | 解决两个目录同 id 的问题 | Pitfalls #10 |
| 6 | 用 `ui.*` 组件替代手写 DOM | Mental model |

---

## 九、你截图里那个问题的真正原因

你同时看到**两个界面画着同样的东西**：

| 位置 | 是什么 | 代码 |
|---|---|---|
| **左侧大面板** | PANES_AREA 的 pane | WorkbuddyPane（hwb-*） |
| **右侧小卡片** | 
egisterSettingsPage 的设置页 | WorkBuddyCardHost → card.js（dsm-workbuddy-*） |

两者都画了：积分、账号列表、服务设置、轮询间隔、限流冷却、自动签到。

实测重复度：

`
pane 里的设置项引用:      7 处
card.js 里的同名设置项:  24 处
`

**这正是官方 Pitfalls 第 10 条「one id, one file」的变体**：
一个插件、两套 UI、同一份设置，各自独立实现。

### 为什么会这样

我一开始把 card.js（从 DSH 移植的完整卡片）挂到了设置页，
后来发现「点右下角打开的是 pane」，又把同样的功能在 plugin.js 里重写了一份。

**正确做法只有一个**：一处定义，另一处复用。

---

## 十、按官方规范的改造方案

### 最终形态

`
STATUSBAR_AREAS.right      →  WB 5,632.40 积分（点击打开 pane）
COMPOSER_AREAS.underside   →  DSH 那个「WB CN 积分」浮层  ← 对齐最像的部分
PANES_AREA                 →  概览：积分 + 账号状态 + 签到按钮（不放设置）
registerSettingsPage       →
    ├─ general   （服务设置：轮询间隔 / 自动换号 / 冷却 / 自动签到）
    ├─ pool      （账号池：成员、隐藏、排序）
    ├─ models    （逐模型设置）
    └─ accounts  （账号管理：添加、登录、转移）
`

### 为什么这样分

| 规范条款 | 要求 | 我们的做法 |
|---|---|---|
| Plugin settings pages | 「**别**为设置做 dialog、pane 或 sidebar row」 | 设置全部移出 pane |
| children | 会**折叠出子页**，按 order 排 | 四个子页 |
| COMPOSER_AREAS.underside | 输入框下方浮动条 | 放 DSH 的积分浮层 |
| Pitfalls #3 | 不硬编码颜色 | 4 处要改 |

### 迁移顺序（每步可独立验证）

1. **删 pane 里的设置区块** —— 先减后加，界面立刻不再重复
2. **把设置做成 
egisterSettingsPage 的 children** —— 用 ToggleRow / Select* 原语
3. **建 COMPOSER_AREAS.underside 的积分浮层** —— 这是 DSH 最标志性的界面
4. **修 4 处硬编码颜色**
5. **消除两个目录同 id**（desktop-plugins/ 与 plugins/<id>/desktop/ 保留一个）

---

## 十一、三个关键事实（已从源码确认，非文档推断）

| 问题 | 结论 | 证据 |
|---|---|---|
| ToggleRow / ListRow / SegmentedControl 是否导出？ | **是** | sdk/index.ts 各有 1-2 处导出 |
| 
egisterSettingsPage 支持 children？ | **是** | src/contrib/settings-pages.ts:59 — children?: PluginSettingsSubpage[] |
| COMPOSER_AREAS.underside 真实存在？ | **是** | src/chat/composer/contrib.ts:32 |

### COMPOSER_AREAS 完整清单（源码 app/chat/composer/contrib.ts:32）

`javascript
export const COMPOSER_AREAS = {
  top:          'composer.top',           // 输入框上方横幅
  bottom:       'composer.bottom',        // 输入框下方一行
  underside:    'composer.underside',     // 整个输入区下方浮动条 ← DSH 浮层位置
  leading:      'composer.leading',
  actions:      'composer.actions',
  middleware:   'composer.middleware',
  attachments:  'composer.attachments',
  microActions: 'composer.microActions',
  atCompletions:'composer.atCompletions',
  modelPill:    'composer.modelPill',
  contextMenu:  'composer.contextMenu',
}
`

### PluginSettingsPage 类型（源码）

`	ypescript
export interface PluginSettingsSubpage {
  id: string          // 成为 ppage URL 参数
  title: string
  render: () => ReactNode
}

export interface PluginSettingsPage {
  id: string
  title: string
  icon?: string              // codicon 名
  order?: number             // 升序
  render: () => ReactNode    // 落地页
  children?: PluginSettingsSubpage[]   // ← 子页，选中后折叠显示
}
`

设置页的 area 常量：SETTINGS_PLUGINS_AREA = 'settings.plugins'

---

## 十二、结论

**Hermes 的插件模型足够支撑 100% 复刻 DSH 卡片，我之前的实现没用对地方。**

| DSH 界面 | 应该挂在哪 | 现状 |
|---|---|---|
| ComposerCredits 积分浮层 | COMPOSER_AREAS.underside | **没用** |
| 设置面板的子页 | 
egisterSettingsPage.children | **没用**（塞在 pane 里） |
| 完整卡片页 | ROUTES_AREA + SIDEBAR_NAV_AREA | **没用** |
| 状态栏积分 | STATUSBAR_AREAS.right | 用了 |
| 侧栏概览 | PANES_AREA | 用了，但塞了设置 |

**三个「没用」是我这几轮改来改去却总不对的根本原因**——
我一直在同一个 pane 里改样式，而正确的位置根本没被使用。
