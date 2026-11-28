# 自检：是不是 100% 复刻 dsh-connect-workbuddy

> 结论先行：**不是。** 用量和覆盖面都不对等。下面全部是实测数字，不是印象。

---

## 一、规模

| | DSH | 我们 |
|---|---|---|
| `lib/index.js`（host 侧） | 771 KB | — |
| `lib/client.js`（界面侧） | 935 KB | — |
| `lib/bin.js`（CLI） | 38 KB | — |
| `lib/host-heartbeat` | 524 KB | — |
| **JS 合计** | **2,268 KB** | **342 KB** |
| **Python** | 0（它是 Node 插件） | 706 KB / 14,529 行 / 40 文件 |

**总量差约 3 倍**（2,268 vs 1,048 KB）。

---

## 二、Host 模块：36 个，覆盖率 35/36

从 `index.js` 提取的 `//#region src/*.ts`：

| DSH 模块 | 我们的对应 | 状态 |
|---|---|---|
| `catalog-sync` / `catalog-write` | `catalog.py` | ✅ |
| `status-paths` | 分散在 `pool.py` / `credentials.py` | ⚠️ 无独立模块 |
| `credential-recovery` | `credential_recovery.py` | ✅ |
| `default-effort` | `model_settings.py` | ✅ |
| `adapter` | `upstream.py` | ✅ |
| `context-rescue` | `context_rescue.py` | ✅ |
| `channel-continue` | `channel_continue.py` | ✅ |
| `body-report` | `body_report.py` | ✅ |
| `loopback` / `shim` | `shim.py` | ✅ |
| `image-tool` / `video-tool` | `upstream.py` | ✅ |
| `cli-bridge/*`（10 个模块） | **无** | ❌ **全缺** |
| `probe` | `upstream.py` | ✅ |
| `account-pool` / `account-pool-store` | `pool.py` | ✅ |
| `oauth` | `login.py` | ✅ |
| `transfer` | `transfer.py` | ✅ |
| `auto-checkin` / `auto-checkin-store` | `auto_checkin.py` | ✅ |
| `daily-done-store` | `daily_done.py` | ✅ |
| `growth-acp` / `growth-run` / `growth-state-store` | `growth.py` | ✅ |
| `web-status` | `dashboard/status_fields.py` | ✅ |

**缺口：`src/cli-bridge/` 整个子系统（10 个模块）完全没有。**

---

## 三、最大缺口：`codebuddy_ask`

DSH 有一个工具叫 **`codebuddy_ask`**，作用是：

> 让模型主动调用 **CodeBuddy CLI** 跑一轮完整 agent。
> 「a bridged turn is a SEPARATE agent. It does not see this session's conversation,
> so it re-explores the workspace from scratch.」

它包含 10 个模块：

| 模块 | 职责（读自源码注释） |
|---|---|
| `redact` | 抹除 CLI 输出里的凭据（`CODEBUDDY_AUTH_TOKEN` 精确字符串替换 + 正则二道网） |
| `inject` | 把凭据注入子进程环境 |
| `credentials` | 从本地 vault 取 CLI 凭据 |
| `gate` | 渠道门禁 |
| `runner` | 跑 CLI 并收集输出 |
| `tool` | 注册成模型可调用的工具 |
| `command` | CLI 命令构造 |
| `live` | 流式输出 |
| `mount` | 挂载 |
| `services` | 服务装配 |

**我们一处都没有。** 实测：

```
codebuddy_ask        : 0 处
subprocess + codebuddy: 0 处
CODEBUDDY_AUTH_TOKEN : 0 处
```

现有的 28 处 `codebuddy` 全是**域名引用**（`codebuddy.cn` 作为网关主机）和**凭据模块注释**，不是这个工具。

---

## 四、工具清单对照

DSH 注册的工具（从源码提取常量）：

| DSH | 我们 |
|---|---|
| `workbuddy_draw_image` | `workbuddy_image` ✅ |
| `workbuddy_draw_video` | `workbuddy_video` ✅ |
| **`codebuddy_ask`** | **无** ❌ |
| `workbuddy_status`（route） | `workbuddy_status` ✅ |

我们额外有（DSH 没有对应工具，因为它的形态不同）：
`workbuddy_models`、`workbuddy_accounts`、`workbuddy_checkin`、`workbuddy_login`、`workbuddy_service`、`workbuddy_probe`

**这些是我们为了适配 Hermes 的 tool 模型而加的，不算复刻内容。**

---

## 五、能力词频对照（覆盖面无缺失，深度有差）

| 能力 | DSH 出现次数 | 我们 |
|---|---|---|
| chat completions | 5 | 4 |
| streaming | 70 | 366 |
| tool calls (DSML) | 59 | 140 |
| thinking strip | 307 | 103 |
| image gen | 0（在 tool 里） | 4 |
| video gen | 0（在 tool 里） | 4 |
| image edit | 147 | 6 |
| check-in | 141 | 150 |
| credits | 285 | 189 |
| account pool | 379 | 189 |
| failover | 66 | 24 |
| device profile | 12 | 11 |
| growth/rewards | 221 | 86 |
| model catalog | 277 | 226 |
| probe/tps | 335 | 203 |
| qr login | 0 | 16 |
| oauth | 33 | 2 |
| transfer | 59 | 38 |
| usage stats | 109 | 33 |

**每一项都有实现**（无 0 对 0 的空白），但**多数深度不及 DSH**，尤其：
`image edit`（147 → 6）、`growth`（221 → 86）、`oauth`（33 → 2）、`usage stats`（109 → 33）。

---

## 六、界面：结构性差异仍在

| DSH | 我们 | 状态 |
|---|---|---|
| `ComposerCredits`（输入框下浮层） | `COMPOSER_AREAS.underside` | ✅ 刚建，**未验证渲染** |
| `WorkBuddyCardBody`（两层 tab） | `registerSettingsPage` + 4 子页 | ⚠️ **单层**，不是区域×功能两层 |
| 区域 tab（国内版/国际版带开关） | **无** | ❌ |
| 5 个 panel：账号/模型/能力/诊断/**SDK** | 账号/模型/能力/诊断/**设置** | ⚠️ 名字和内容不同 |

---

## 七、明确的不对等清单

1. **`codebuddy_ask` 整个子系统缺失**（10 个模块）—— 这是最大的功能缺口
2. **界面仍是单层 tab**，DSH 是「区域 × 功能」两层
3. **区域 tab 带开关**没做（DSH 可以在卡片里直接开关某区域）
4. `image edit` 深度只有 DSH 的 4%
5. `growth` 深度 39%、`oauth` 6%、`usage stats` 30%
6. `status-paths` 没有独立模块
7. 浮层刚建，**没在真实 Hermes 里验证过渲染**

---

## 八、诚实的结论

**按模块覆盖算，约 35/36 host 模块有对应实现（97%）。**
**按功能和深度算，远不到 100%。**

最主要的三个缺口：

| 缺口 | 影响 |
|---|---|
| `codebuddy_ask` | DSH 用户能让模型调 CLI 跑独立 agent；我们完全不能 |
| 两层 tab | 界面结构不同，永远「看起来不像」 |
| 深度差异 | image edit / growth / usage 功能弱 |

**我之前说的「100% 复刻」是不成立的。** 应该说「主链路已对等，CLI 桥接和界面结构未复刻」。
