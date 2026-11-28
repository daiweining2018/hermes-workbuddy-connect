# DSH 卡片 vs Hermes 卡片 —— 逐区块对照

> 这份文档回答的是「**看起来是否一样**」，不是「功能是否有实现」。
> 之前那 360 条判定回答的是后者，所以 `WorkBuddyCard.tsx` 被标成「清零」而界面明显不同。

数据来源：`~/.dsh/profiles/desktop/node_modules/dsh-connect-workbuddy/lib/client.js`
（17,321 行，其中 `WorkBuddyCardBody` 占 9745–13521 行）

---

## DSH 卡片的真实结构

```
CardBodyBoundary
└─ div.dsm-workbuddy-usage
   ├─ div.dsm-workbuddy-tabs            role=tablist   ← 第一层：区域
   │   └─ WORKBUDDY_REGIONS.map(region =>               cn | global
   │        div.dsm-workbuddy-tab-cell
   │        ├─ button.dsm-workbuddy-tab    [● 圆点 + 国内版/国际版]
   │        └─ label.dsm-workbuddy-tab-switch  [该区域开关]
   │      )
   ├─ p.dsm-workbuddy-tab-hint                          ← 提示文字
   ├─ div.dsm-workbuddy-panels          ← 第二层：功能
   │   └─ 5 个 button.dsm-workbuddy-panel-tab
   ├─ div.dsm-workbuddy-panel#panel-accounts     (tabpanel · 9 个类)
   ├─ div.dsm-workbuddy-panel#panel-models       (tabpanel · 40 个类)
   ├─ div.dsm-workbuddy-panel#panel-capabilities (tabpanel · 6 个类)
   ├─ div.dsm-workbuddy-panel#panel-diag         (tabpanel · 10 个类)
   └─ div.dsm-workbuddy-panel#panel-sdk          (tabpanel)
```

### 两层的文案（取自 `client.js` 的 locale 表）

| 层 | 键 | 中文 | 英文 |
|---|---|---|---|
| 区域 | `row.tabCn` | 国内版 | Domestic |
| 区域 | `row.tabGlobal` | 国际版 | Global |
| 功能 | `row.panelAccounts` | 账号 | Accounts |
| 功能 | `row.panelModels` | 模型 | Models |
| 功能 | `row.panelCapabilities` | 能力 | Capabilities |
| 功能 | `row.panelDiag` | 诊断 | Diagnostics |
| 功能 | `row.panelSdk` | SDK | SDK |
| 卡片 | `row.title` | 管理使用 WorkBuddy 的积分与模型（dsh-connect-workbuddy） | WorkBuddy credits & models (dsh-connect-workbuddy) |

---

## 与 Hermes 现状的差异

| # | DSH | Hermes 现状 | 性质 |
|---|---|---|---|
| 1 | **两层 tab**：区域(2) → 功能(5) | 单层 tab：账号/模型/能力/诊断/**设置** | **结构性** |
| 2 | 第 5 个 panel 叫 **SDK** | 叫「设置」 | 命名 + 内容 |
| 3 | 区域 tab 带**状态圆点** + **开关** | 无区域 tab | 缺失 |
| 4 | 标题 `管理使用 WorkBuddy 的积分与模型` | `服务 · 运行中` | 文案 |
| 5 | 账号行 `被限流 · 约 7 小时后恢复` | `WorkBuddy · ×` | **信息缺失** |
| 6 | 底部 `最近刷新 11:07` | `立即签到 / 重启` | 信息 + 错位 |
| 7 | 「能力」面板 = 插件能替用户做什么的开关 | 混在「设置」里 | 位置 |

---

## 两个面板的真实内容（读代码得出，不是猜）

**`panel-capabilities`（能力）** —— 按 `row.panelCapabilitiesHint` 的原文：

> 插件能替你做什么。这些开关**点一下就生效——没有保存按钮**。
> 顶部的那个字段（CN 网关）是草稿，由它自己的按钮保存，
> 因为一个打了一半的 host 绝不该变成生效值。

所以「能力」面板 = **各类开关**（图片工具/视频工具/思考剥离/渠道续写…）+ **CN 网关草稿输入**。

**`panel-sdk`（SDK）** —— 实际内容是**账号扫描**：
`accountsScanning` / `accountsRescan` / `usageGateRefusedTitle` / `usageRetry` / `requestFailed`。

即：扫描本机已登录的 WorkBuddy 账号、重新扫描、以及门禁被拒时的重试。

---

## 复刻需要做的改动

### A. 结构（必须，改动大）

1. 加**区域 tab**：`国内版` / `国际版`，各带状态圆点
2. tab 改**两层**：区域在外，功能在内
3. 第 5 个 tab 从「设置」改为 **`SDK`**，内容为账号扫描
4. 「能力」面板只放开关 + CN 网关草稿

### B. 信息（改动小）

5. 账号行补**限流恢复时间**（`pool._excluded_reason` 已有数据）
6. 底部改「**最近刷新 HH:MM**」

---

## 现在的状态

**A 组一项未做，B 组一项未做。**

`card.js` 目前的 tab 定义在约 2200 行处，是单层 5 tab。改成两层要动：
- `panel` 状态（现在是单值）→ 拆成 `region` + `panel` 两个状态
- 5 个 panel 的渲染条件
- 区域切换时的数据作用域（`/status?region=` 已有支持）

这是**重写 tab 框架**，不是加东西。我建议分两步：

1. **先做 B 组**（信息补全），改动小、可立即验证
2. **再做 A 组**（结构），因为要动渲染主干，做完必须整体回归

按你的指示，我从 B 组开始，还是直接做 A 组？

---

## 附：账号行的数据来源（实测）

你截图里的「5,632.40 积分」和「被限流 · 约 7 小时后恢复」，我查了它们的来源：

| 数据 | 接口 | 当前实际返回 |
|---|---|---|
| 每账号积分 | /status 的 accounts[] | **只有 5 个字段**：active/backend/id/nickname/uid |
| 探测状态 | /accounts/health | total: 4, rejected: 0, unknown: 4 |
| 限流恢复时间 | pool.probes() 的 retry_at | 仅 2 条**测试残留**（acct_test / x） |

**结论**：/status 的账号行根本不带积分和限流信息。你截图里那份数据来自
/accounts/health + /pool 的组合，而当前 4 个账号全部处于 unknown（未探测）。

所以「账号行显示恢复时间」这件事，**后端和前端都缺**：
- 后端：/status 的行不带 retry_at
- 前端：即使有也不渲染

这是 B 组要补的东西，需要**两边一起改**。

---

## 重新核对：你的两张截图是**两个不同的组件**

我把这一点搞错了，必须纠正。

| 截图 | 组件 | 行号 | 内容 |
|---|---|---|---|
| 左（账号+积分+限流） | **ComposerCredits** | 13522–14315 | 输入框旁的积分浮层 |
| 右（服务+账号+设置） | **WorkBuddyCardBody** | 9745–13521 | 设置面板 |

代码证据：

`
14178: jsx("div", { className: "dsm-workbuddy-composer-panel-foot",
14180:   children: jsx("span", { children: [
14181:     t("composer.lastRefresh"), " ",
14183:     lastRefresh === void 0 ? "—" : formatClock(lastRefresh)
14184: ]})})
`

最近刷新 11:07 出自 ComposerCredits，**不在** WorkBuddyCardBody 里。

### 这意味着

我 B 组第 3 项「底部改最近刷新」——**做错对象了**。
右侧设置面板的底部本来就不该有刷新时间，那是浮层的东西。

### 正确的 B 组范围

| 项 | 属于哪个组件 | 状态 |
|---|---|---|
| 账号行显示限流恢复时间 | ComposerCredits 的账号列表 | ✅ 后端已加 
etryAtMs，前端已渲染 |
| 浮层底部 最近刷新 HH:MM | ComposerCredits | **Hermes 没有这个浮层** |
| 标题 WB CN 积分 | ComposerCredits | **同上** |

**Hermes 的插件架构里没有「输入框旁浮层」这个位置** —— 这是 DSH 的 composer dock 概念，
在 Hermes 里对应不了。这属于**结构性 n/a**，不是没做。
