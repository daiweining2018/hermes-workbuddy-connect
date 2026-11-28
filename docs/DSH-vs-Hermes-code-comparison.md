# workbuddy 插件：DSH 版 vs Hermes 版 代码对比

- **DSH 版**：`dsh-connect-workbuddy` v5.31.1（`Downloads/Hermes-connect-workbuddy/dsh-connect-workbuddy-main`）
- **Hermes 版**：`hermes-workbuddy-connect` v0.33.0（`Downloads/Hermes-connect-workbuddy`，未提交改动 34 文件 / +4,123 行）
- 核对于 2026-11-26，数字均为实测（`wc -l` / grep），不是抄文档

---

## 一句话

**同一份产品需求，两个宿主的两种落地方式。**
DSH 版是「宿主里的一等 model provider + 一套插槽 UI」（TS/React，68.7k 行源码、73.4k 行测试）；
Hermes 版是「一个自带回环服务、自带 provider 子插件的独立插件」（Python 34.3k 行 + 手写 DOM UI 10.9k 行、15.1k 行测试）。
核心业务逻辑（上游接口、账号池、积分、探测、DSML 恢复）两边逐模块对得上；**差异集中在接入层与界面载体**，因为它们由宿主 API 决定，不由代码质量决定。

---

## 一、规模对照

| 维度 | DSH 版 | Hermes 版 | 倍数 |
|---|---|---|---|
| 版本 | 5.31.1 | 0.33.0 | — |
| 源码行数 | 68,685（TS 55,233 + TSX 13,452） | 34,324（Py 34,324 中含测试；根模块 15,421）+ JS 8,175 + CSS 2,741 | DSH ≈ 2.3× |
| 源文件数 | 106（host 58 / client 38 / cli-bridge 10） | py 34 + desktop 4 JS + 3 CSS + dashboard 4 + provider 2 | — |
| 主入口 | `src/index.ts` 5,195 行 | `__init__.py` 819 行 | — |
| 最大模块 | `upstream.ts` 6,568 行 | `upstream.py` 2,115 行 | — |
| 第二大 | `client/WorkBuddyCard.tsx` 4,826 | `shim.py` 1,829 | — |
| 测试 | 230 spec / 73,446 行 / **3,693** 个用例 | 85 文件 / 15,127 行 / **722** 个用例 | 用例 5.1× |
| 文档 | 52 篇 docs（含审计/取证/回复） | 6 篇 docs + 856 行 CHANGELOG | — |
| 界面实现 | React 组件 38 个，槽位注入 | 手写 DOM `card.js` 3,578 行 + `plugin.js` 2,777 行 + **自带迷你 React** `react-lite.js` 382 行 | — |

DSH 版的测试量是 Hermes 版的 5 倍——它是公开发布到 npm 的包，每条上游行为都要有回归断言；Hermes 版是自用插件，测试集中在决策逻辑（排名、排除原因、故障分诊、原子写）与渲染契约。

---

## 二、四个架构级差异（真正的代码差异）

### A. 模型怎么进入宿主 —— 同进程 vs 回环 HTTP

| | DSH | Hermes |
|---|---|---|
| 机制 | `src/adapter.ts` 用 `@earendil-works/pi-ai` 的 `createProvider` + `openAICompletionsApi`，经 `PiAiAdapter` 注册进 `@deepseek-ai/dsh-llm` seam | `shim.py` 在 `127.0.0.1:8791` 起一个 OpenAI 兼容服务（`/v1/chat/completions`），再由 `provider_install.py` 安装 `provider/`（kind: `model-provider`）把 `workbuddy` provider 指过去 |
| 边界 | 函数调用，类型化 `Context` / `StreamChunk` | HTTP + JSON，`provider/__init__.py` 用 `urllib` 发请求、`resolve_api_key_secret` 返回占位 key |
| 代价 | 无序列化开销，但绑定 pi-ai 与 DSH LLM 的版本 | 多一层进程内 HTTP（含 Host/Origin 校验），换来对宿主的零内部依赖 |

`provider_global/`（157 行）是国际版的同一套机制，`catalog-global.json` 独立。

### B. UI 载体 —— 槽位组件 vs 声明式贡献 + 手写 DOM

- **DSH**：38 个 React 组件注册进宿主槽位——设置卡片、composer 积分挂件、侧边栏行、模型选择器标签、额度通知。样式在 `client/styles.ts`（2,066 行）。
- **Hermes**：宿主只给四类位置（statusBar chip / pane / palette / settings page，见 `desktop/plugin.js`），卡片是一棵手写 DOM 树（`card.js`，7 个 tab），配一个 382 行的迷你 React 运行时（`mount()` 里带渲染错误边界）。CSS **逐字节抄上游**（`upstream-card.css` 1,868 行 + `card-extra.css` 534 行）。
- **当前重心不同**：Hermes 版最近 8 个提交（0.24 → 0.31）全在把卡片从"自己画的样式"迁移到"上游自己的 class"（`settings`/`diagnostics`/`transfer`/`region cards`/`model rows`/`pool grid`/`checkin header`）——即视觉与结构对齐。DSH 版这几个版本在修宿主兼容（#288 降级要说明、#289 profile 兼容两代宿主）。

### C. 交互入口 —— 人点面板 vs agent 调工具（最本质的产品差异）

| 能力 | DSH 版 | Hermes 版 |
|---|---|---|
| LLM 工具 | 只有 2 个：`workbuddy_draw_image`、`workbuddy_draw_video`（默认关闭，逐区授权） | **9 个**：`workbuddy_status` / `models` / `accounts` / `checkin` / `login` / `service` / `probe` / `image` / `video` |
| CLI | `bin: dsh-connect-workbuddy`（`src/bin.ts`） | `hermes workbuddy <subcommand>`（`workbuddy_cli.py` 996 行） |
| 主要入口 | 设置卡片（人点） | 对话（agent 调）+ 设置卡片（人点） |
| 权限模型 | 工具默认关闭，`image_tool` / `video_tool` 必须逐区勾选才注册 | 读类工具常开、花钱类工具默认关闭（`_media_tools_enabled()` 失败即关闭） |

Hermes 是 agent 运行时，"用户对 agent 说话"才是主界面，所以把 7 项运维能力做成工具；DSH 是 IDE harness，"用户看面板"是主界面，所以做成卡片。**这不是功能差，是入口不同。**

### D. 宿主硬边界 —— 1,900 行代码在 Hermes 无对应

`docs/NON-GOALS.md` 逐文件列出（占上游界面 20,863 行的 **9%**）：

| 上游文件 | 行数 | 依赖 | Hermes 状况 |
|---|---|---|---|
| `WorkBuddyModelLabel.tsx` | 720 | `ctx.slots` 模型选择器座位 | 无此插槽 |
| `model-label-seat.ts` | 198 | 同上 | 无 |
| `ComposerCreditsGate.tsx` | 198 | composer 插槽 | 无 composer 扩展点 |
| `busy-icon.tsx` | 248 | 状态栏图标座位 | 有 chip，无逐模型图标位 |
| `WorkBuddyQuotaNotice.tsx` | 143 | `shell.quota-notice` 通知链 | 无可注册通知链 |
| `settings-jump.ts` | 318 | DSH 设置页导航 | 插件不能跳转 |
| `BusyOverlay.tsx` | 75 | 全屏遮罩插槽 | 无遮罩扩展点 |

这些能力在 Hermes 侧**换了位置而非删除**：composer 挂件 → 插件自有面板；模型选择器「新」标记 → 模型 tab 的 `新` 徽章；busy 遮罩 → 诊断 tab 的用量折线 + `shim-events.jsonl` 实时速度；额度提示 → shim 失败文案里的 `friendly` 原因。

另外 **`host/cli-bridge/` 10 个文件整体 n/a**（CodeBuddy CLI 桥接：gate/inject/mount/runner/redact/services/tool…）：Hermes 没有"同机 CLI 会话"这个概念，也就没有要桥接的东西。

---

## 三、模块级对等（`docs/PARITY-MATRIX.md` 的账 + 我的核对）

逐模块审计 83 个上游模块：

| 判定 | 数量 | 含义 |
|---|---|---|
| `equivalent` | 3 | 同职责、同可观察行为 |
| `partial` | 62 | 能做，但有可点名的缺口 |
| `missing` | 0 | 在 Hermes 上适用但未实现 |
| `n/a` | 18 | 宿主结构差异，不可或不应逐字对等 |

356 条具体断言的处置：**167 已补齐（resolved）、86 部分保留（part-kept）、107 宿主限制（n/a）**。

**文档与代码的偏差（我实测）：**
- PARITY-MATRIX 基于 **5.30.0**，DSH 已到 **5.31.1**，#288/#289 两个版本的改动未纳入
- 文档说"43 条路由"，`dashboard/plugin_api.py` 实际 **53 条**
- docs 写对等度 76% 界面 / ≈95% 后端，是不带权重的粗算，可参考不宜引用为结论

---

## 四、真实缺口（part-kept 里最有分量的）

| 缺口 | DSH 做法 | Hermes 现状 | 性质 |
|---|---|---|---|
| 逐模型 busy 图标 | 12px SVG：空闲火箭 / 1–3 个黄橙红小人 / 划掉 | chip 上"颜色点 + 等级词"，只有 idle/normal/busy/unknown 四级 | 视觉资产，非数据缺失 |
| busy 遮罩 | 全局不可关闭遮罩（`VeilSpinner`） | 只禁用当前按钮，不同操作可并行 | 宿主无遮罩面 |
| 账号池排序 | **七键**同时排（可用优先 + 快过期 + 手动序 + 将到期额 + 总额 + 最新 token + id） | 用户选**一根轴**（available/expiring/credits/newest）+ `suggest()` 单独回答"下一个用谁" | 决策模型更简单 |
| 免水印生图模型 | `IMAGE_MODEL_NO_WATERMARK = 'hunyuan-image-v3.0'` 常量 + 卡片选择器（约 6 vs 11.1 积分/张） | 只有工具 `model` 参数，卡片无选择器 | 缺 UI |
| 成长中心（兑换档位 / 点亮今日活跃） | `growth-acp.ts` 走控制台 ACP 通道（JSON-RPC over SSE） | `growth.py` 663 行有实现，但 `growthRedeem` / `growthActivity` 开关未接 | 接了一半 |
| 像素级逐屏比对 | 有 `docs/assets/*.png` 取证 | CSS 已逐字节复制、DOM 关键块已对齐，未做逐屏截图对比 | 未做 |
| 卡片级错误边界 | `CardBodyBoundary` | `react-lite.mount()` 捕获渲染抛错并保留上一帧 | 等价（宿主无 class 边界） |
| 测试密度 | 3,693 用例 | 722 用例 | 差 5 倍 |

反向：**Hermes 版有几处是 DSH 版没有的** —— 9 个 LLM 工具、`hermes workbuddy` 子命令、`workbuddy_bridge` 服务管理工具（进程启停）、状态栏常驻 chip。

---

## 五、共同继承的硬骨头（两边都在打同一场仗）

这部分代码形态不同、结论相同，说明它们是**上游行为的真实约束**，不是实现选择：

1. **DSML 泄漏恢复**：DSH `dsml-recovery.ts` 1,603 行 / Hermes `dsml.py` 1,300 行 —— 模型把工具调用写进正文时的恢复
2. **11128 / 6020 系故障分诊**：两边都用"业务码 → 明确句子"的表，而不是转述上游 i18n key
3. **原子写**：DSH `at-rest.ts` / Hermes `state_files.py`（mkstemp + fsync + os.replace + Windows PermissionError 重试）——两边都踩过 Win 上 replace 的坑
4. **账号池排除原因**：必须说"原因 + 补救"，且**传输失败不能等同于账号坏了**
5. **限流按请求体积触发**：探测必须发 ~25k 真实体积，不能用 ping
6. **不重试排队**（`x-should-retry: false`）：位次几千的重试只是白烧请求

---

## 六、结论

| 维度 | 谁更强 |
|---|---|
| 功能完整度 | **DSH 版**（83 模块 0 缺失，边界处理厚） |
| 代码规模/测试覆盖 | **DSH 版**（2.3× 代码，5.1× 用例） |
| 视觉还原度 | **DSH 版**（原生插槽），Hermes 版正在追（0.24→0.31 八个版本） |
| agent 可用性 | **Hermes 版**（9 个工具 + 子命令 vs 2 个工具） |
| 宿主侵入度 | **Hermes 版更低**（自有回环 + 子插件，不依赖宿主内部 seam） |
| 部署形态 | DSH：npm 包 + bundle patch；Hermes：单目录插件 + 安装 provider 子插件 |

**如果你是消费者**：DSH 版是成熟产品，Hermes 版是"95% 后端 + 76% 界面"的可用移植，缺的主要是视觉与遮罩类交互。
**如果你在改 Hermes 版**：接下来性价比最高的是 ①接 growthRedeem/growthActivity ②卡片加免水印模型选择器 ③补逐模型 busy 图标（数据 `/busy` 已有）④把 PARITY-MATRIX 从 5.30.0 升到 5.31.1。

---

## 附：本次核对中确认的路径变化

- `C:\Users\daiwe\Downloads\dsh-connect-workbuddy-main` **已不存在**
- DSH 源码现在在 `C:\Users\daiwe\Downloads\Hermes-connect-workbuddy\dsh-connect-workbuddy-main`（v5.31.1，未纳入 Hermes 仓库 git 跟踪）
- Hermes 插件已安装副本 `~/AppData/Local/hermes/plugins/hermes-workbuddy-connect` 与源码目录内容一致（仅 `.pyc` / `.bak` 差异）
