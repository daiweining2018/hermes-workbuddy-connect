# dsh-connect-workbuddy 完整解析与 Hermes 对等实现

对 `C:\Users\daiwe\Downloads\dsh-connect-workbuddy-main`（v5.14.x，MIT © LaoDing / dingminhua）逐文件解析的结果，以及我们在 Hermes 上的对应实现。

- 对方规模：`src/*.ts` **42,379 行 / 46 个模块**，加 `client/`（UI）与 `cli-bridge/` 共约 **66,000 行**。
- 我们：Python 半边 `bridge.py` + `upstream.py` + `catalog.py` + `dashboard/` + `desktop/plugin.js`，本轮之后约 **6,500 行**。

## 一、架构差异（决定了哪些功能怎么实现）

| | dsh-connect-workbuddy | 本插件 |
|---|---|---|
| 上游客户端 | 自带 `upstream.ts`（6237 行）直连 `copilot.tencent.com` / `workbuddy.ai` | 桥接 `workbuddy2api`（127.0.0.1:8790）负责 chat；`upstream.py` 直连补足桥接没有的文档 |
| 请求改写 | `prepareChatBody` + `shim.ts`（2423 行）全权控制请求字节 | 暂无中间层，请求字节由桥接决定（**这是 11128/关闭思考/设备身份类功能的缺口**） |
| 宿主接入 | DSH bundle（`index.ts` 4912 行注册模型、工具、命令） | Hermes 插件（provider + 工具 + 桌面卡片） |
| 凭证 | 自解密桌面端凭据（`at-rest.ts`/`windows-acl.ts`/`turing-sdk.ts`） | 复用桥接已解密的 `~/.workbuddy2api/accounts/*.json` |

结论：**读类、媒体类、账号类功能都能直接做**（我们已有 token）；**改请求字节类功能需要一个本地 shim**（下一波）。

## 二、逐模块对照

### 已等价实现

| 模块 | 作用 | 我们的实现 |
|---|---|---|
| `catalog.ts` / `catalog-sync.ts` | 模型目录、倍率、上下文 | `catalog.json` + `catalog.py`，桥接 `/v1/models` 合并 |
| `promo.ts` (819) | 活动标签（夜间折扣/限时免费），按 `schedule` 窗口判定 | **本轮新增** `upstream.promotions()` / `window_active()`，已见 6 个模型带标签 |
| `benefits.ts` (114) | 权益（异常补偿 / 新人礼）可领判定、3 天内标红 | **本轮新增** `upstream.benefits()` / `claim_benefit()` |
| `probe.ts` (633) | 可用性测试：真实 25k 输入，429 恢复时间从**响应体**解析 | **本轮新增** `upstream.probe()` + `parse_reset_time()`，实测 glm-5.2 2.5s 可用 |
| `busy.ts` (287) | 模型负载（只读、免费） | **本轮新增** `upstream.busy()`（国际版无此端点，软失败） |
| `account-pool.ts` (780) / `account-pool-store.ts` | 多账号、切换、429 换号、冷却 | `bridge.py` 账号池 + 面板切换/删除 + 冷却时长设置 |
| `auto-checkin.ts` (323) | 每日签到、连续天数 | 桥接 `auto_checkin_enabled` + 面板签到 |
| `off-thinking.ts` (210) | 9 个模型拒绝 `reasoning_effort:"off"` 的硬墙 | 数据已抓（见下表「待做」） |
| `cn-gateway.ts` (146) | 国内网关白名单兜底（SNI 被重置时的替代主机） | 待做（小） |
| `transfer.ts` (322) | 账号导入/导出 | 待做（小） |
| `tps.ts` (369) | tokens/s 测速 | 待做（小，可复用 probe 的计时） |
| `status-paths.ts` / `web-status.ts` | 设置卡片的 HTTP 面 | 我们的 `dashboard/plugin_api.py`（13 条路由） |
| `credits`（`upstream.fetchCredits`） | 真实余额 | `bridge.credits()`（账单接口逐账号汇总） |

### 需要 shim 才能做（请求字节类）

| 模块 | 作用 | 缺口 |
|---|---|---|
| `shim.ts` (2423) | 把 DSH 的模型请求翻译成上游协议，注入设备/会话头 | 桥接替我们做了翻译，但不让我们注入 |
| `prepareChatBody`（`upstream.ts`） | 11128 渠道校验的按句改词、system 头、`tool_choice` 清理 | 同上 |
| `channel-continue.ts` (479) | 11128 后自动「继续」一次 | 同上 |
| `dsml-recovery.ts` (1603) | 上游把工具调用写成正文时，从散文里恢复调用 | 同上 |
| `context-rescue.ts` (300) | 上下文超限的自动救援 | 同上 |
| `body-report.ts` (618) | 请求体积上报/超限提示 | 同上 |
| `native-modality.ts` / 逐模型「关闭思考」 | 每模型 thinking 档位 | 需要按模型改请求体 |
| `device-*.ts` / `at-rest.ts` / `windows-acl.ts` / `turing-sdk.ts` (约 3200 行) | 读桌面端加密凭据、设备指纹两档 | 桥接已替我们解密，指纹头由桥接发 |

### 媒体类（上游有端点，可直接做）

| 模块 | 上游端点 | 状态 |
|---|---|---|
| `image-gen.ts` (589) / `image-tool.ts` (1283) | `POST /v2/images/generations`、`/v2/images/edits` | **已实现** `upstream.image_generate()` + 工具 `workbuddy_image` + `hermes workbuddy image`；实测 6.57 积分/张 |
| `video-gen.ts` (622) / `video-tool.ts` (768) | `POST /v2/videos/generations`、`/v2/videos/tasks` | **已实现** `upstream.video_generate()` + 工具 `workbuddy_video` + CLI；实测 5s 147.86 积分 |
| 目录里的媒体模型 | `hunyuan-image-alpha`、`hunyuan-image-alpha-edit`、`kling-video-v3`、`minimax-video-h3` | 已出现在 58 个 app 目录里 |

### 不适用 / 不必做

| 模块 | 原因 |
|---|---|
| `auth.ts` (2449) / `oauth.ts` (449) / `bin.ts` (793) | DSH 自己的登录与 CLI 壳；我们用桥接的设备登录 |
| `loopback.ts` / `host-peers.ts` / `host-heartbeat.ts` | DSH 的多宿主协商 |
| `pi-ai-runtime.ts` | DSH 的模型运行时 |
| `markup-diagnosis.ts` | 诊断 DSH 自己的 markup 解析 |

## 三、本轮实测（2026-11-20，国内区）

```
GET  https://www.workbuddy.cn/v3/config   200   58 models / 5 promotions / 1 tier
     CLI UA 只回 35 models 且无 promotions —— 这就是 DSH 卡片有标签、桥接没有的原因
活动标签：glm-5.2 夜间折扣（23:00–7:50）、deepseek-v4-* 夜间折扣、space-bunny 限时折扣、hy4flash-free 限时免费
订阅档：glm-5.3 / glm-5.3-flash / kimi-k2.8-preview / kimi-k3.1-pro → 订阅优先
可用性测试：hy4flash-free 25k → 可用 2867ms；glm-5.2 25k → 可用 2565ms
非流式请求被拒：code 11101 "Non-stream chat request is currently not supported" → 探针必须 stream:true
生图：hunyuan-image-alpha 6.57 积分 → 1.55 MB PNG，1024×1024，右下角「AI生成 WORKBUDDY」水印
生视频：kling-video-v3 147.86 积分 → 6.5 MB mp4，1280×720 h264 + aac，5.04 s，左上角「AI生成」水印
生图 body 的 revise/footnote 是 Go BoolWrapper，传 JSON bool 直接 11101 → 不传
视频下载走 COS，会像 billing 一样 IncompleteRead 截断 → 落盘必须流式 + 重试（已修）
权益端点：/billing/meter/{compensation-status,check-gift-claimed} → 404（本区/本账号无活动）
```

## 四、下一波（按用户价值排序）

1. **媒体工具**：`image_generate` / `video_generate` 两个 Hermes 工具 + 面板入口（上游端点已确认，目录里已有 4 个媒体模型）。
2. **shim**：本地回环改写请求体 → 逐模型关闭思考、11128 按句改词、11128 自动「继续」、DSML 恢复。
3. **小件**：国内网关白名单、账号导入导出、TPS 测速、每账号批量签到/批量测试。

## v0.5.0：请求路径已经拿回来

`shim.py` 接管 `/v1/chat/completions`，provider 的 base_url 指向它。原先标为「需 shim」
的六项里，五项已落地并有单测：渠道校验改词（句式匹配）、`off` 档位拦截、排队码措辞、
真实输入置底、标题请求分流；用量身份头为可选开关。

设备身份两档已实现（v0.5.1，`device.py`）：虚拟档 = `sha256(namespace\0salt\0purpose\0uid)[:36]`，
盐 32 字节随机、只在新文件时生成、读不懂即停发；真实档 = 读官方客户端刷新的 `X-Device-Token`
（4 KB 上限、JSON 信封与裸值都吃、5 分钟重读、10 分钟过期）。两档互斥，真 token 在场时
不叠加派生 id。

仍缺：`11128` 之后自动「继续」（需要向宿主消息流注入一条 user turn，Hermes 侧对应
hook 尚未接线）、设备指纹两档（`device-salt`/`device-token` 的加密链，属于客户端取证，
不复刻也能用）。

## 八、v0.6.0：上一轮列出的 12 个缺口，逐条收口

| 缺口 | 状态 | 做法与差异 |
|---|---|---|
| 账号池成员勾选 | 已补 | `pool.json` 的 `members`；「本机有登录」不等于「拿它花积分」，所以默认空 |
| 账号池排序 | 已补 | 四档：可用优先 / 快过期先花 / 积分高优先 / 新登录优先，`rank()` 不改入参 |
| 批量签到 | 已补 | **先查当天状态**，已签的不发写请求；单个失败只标该行，不中断整批 |
| 批量测试 | 已补 | 逐账号 `probe`，单个失败不中断；会花积分，所以只在显式确认后跑 |
| 删除 = 隐藏 | 已补 | `pool-hidden.json`，凭据文件不动——桌面 App 的登录与我们的视图解耦 |
| 企业版识别 | 已补 | `account.enterpriseId` 非空 → 签到/福利禁用。读接口照样列活动标「未领」，所以读到了不等于能领 |
| 福利领取按钮 | 已补 | 面板按 `active && !claimed` 出按钮，3 天内到期标红；企业版不显示 |
| 上下文预算 | 已补 | 逐模型 `context_window`，超过模型自身 `maxInputTokens` 按上限截断（宁可少给，不能给一个上游会拒的值） |
| 默认推理档 | 已补 | 用户设置 → 模型声明的**中档** → 不设。取中档不是最弱档：默认把思考调低是省小钱办大事的反面 |
| 图片核验表 | 已补 | `VISION_VERIFIED` 只收有依据的 id；上游 `supportsImages` 是平台侧声明，不等于模型能看图，没资料一律未核验 |
| off 档位 UI | 已补 | 9 个模型开关**禁用**并写明原因（上游 11133，且会让 `/compact` 连带失败）——比勾选框更硬 |
| 繁忙程度图标 | 已补 | `/busy` 三档；请求失败静默，不拖累其它区域 |
| 折后价 | 已补 | 活动模型旁显示 `1.0 → 0.06`（×0.06） |
| 轮询间隔五档 | 已补 | 1/5/10/30/60 分钟，localStorage，默认 5 |
| 导入导出 | 已补 | 导出**只含 id/昵称/区域/后端，绝不含 token**；导入先预览再确认，且明确不带凭据 |
| 凭据失效建议切换 | 已补 | `pool.suggest()` 只给**一个**名字（池内排序里第一个可用、优先有余额的），且**绝不自动切**——把花费悄悄挪到另一个账号上，正是这套东西要避免的意外 |
| 11128 自动继续 | **未做（有意）** | 续写是症状补丁，改词是病因修复。先上 `shim stats` 量化：0 次就说明改词已经挡住 |
| 输入框积分胶囊 / 侧边栏整页 | **未做（架构）** | 依赖宿主 composer 座位，Hermes 桌面插件没有这个位；卡片内已有等价信息 |
| CLI 路线 `codebuddy_ask` | **未做（可选）** | 绕开客户端指纹层的诊断通道，与「接入模型」无关 |

结论：连接层与账号池已与 DSH 同水平；剩下三条不是能力差距，是**架构位**与**有意取舍**。

## 九、v0.7.0：对 DSH 5.25.2 → 5.30.0 的八个版本

DSH 在 2026-11-20~21 连发 8 个版本。逐条对完，差距是 9 项，其中 5 项属于
「本机行为、不花积分」先做，4 项属于成长中心（真写操作）。

| # | DSH 版本 | 能力 | 我们 | 说明 |
|---|---|---|---|---|
| 1 | 5.26.0 | 连签档位兑换 | ✅ v0.7.0 | 只兑 `available`；`locked`/`claimed` 不碰 |
| 2 | 5.26.0 | 今日活跃点亮（ACP 四步） | ✅ v0.7.0 | 先读热力墙，已活跃不发会话；发后必须轮询确认 |
| 3 | 5.27.0 | 手动兑换/点亮按钮 | ✅ v0.7.0 | 面板按钮 + CLI `growth redeem|activity` |
| 4 | 5.30.0 | daily-done-store | ✅ v0.7.0 | `daily_done.py`，跨日自动失效，绝不写 token |
| 5 | 5.25.3 | 凭据被拒 ≠ 未登录 | ✅ v0.7.0 | `pool.credential_health()` + `GET /accounts/health` |
| 6 | 5.24.15 | 稳定会话键 `X-Conversation-ID` | ✅ v0.7.0 | 默认开，可从 `shim settings` 关；三件套仍每请求现生成 |
| 7 | 5.24.14 | 工具 schema 代理码元转义（11129） | ✅ v0.7.0 | 只摘 `pattern`，其余 schema 字节不变 |
| 8 | 5.24.16 | 长会话 422 body-oversize | ⚠️ 部分 | 只做「认出来 + 给可读建议」，**不做自动折叠重发** |
| 9 | 5.28-5.29 | 每账号已兑换/已点亮状态戳 | ✅ v0.7.0 | 面板按账号显示三档状态与今日活跃 |

### 与 DSH 有意不同的三处

1. **成长域的路径前缀**。DSH 在 `/v2` 与裸路径之间做 404 回退；实测三条路径
   各有各的规矩（签到要 `/v2`、连签不要、热力墙又要），所以我们写死三条常量，
   不做回退——回退会把 404 的成本变成每个请求两次往返。
2. **422 不自动折叠重发**。折叠历史会改变上下文，重发后可能答错；宁可报错让人
   决定。DSH 的折叠策略没有公开的取舍说明。
3. **点亮今日活跃必须二次确认**。DSH 只报「请求已发出」。我们轮询 4×1.5s 读热力墙，
   没点亮就报 `failed` —— 「请求成功」不等于「已点亮」，这两件事必须分开。


## 十、v0.7.0 模块级审计（对 DSH 5.30.0 的 54 个模块）

对表用的是 DSH 的 `src/*.ts` 目录清单（53,341 行），逐个模块找本仓库的对应实现，
找不到的再回读该模块开头注释确认它解决什么问题。本仓库 Python/JS 合计 12,749 行，
体量约 DSH 的四分之一，所以缺口集中在「上游缺陷救援」和「观测」两类。

### 已经对齐的（不再列细节）

账号池三件套（`account-pool` / `-run` / `-store`）、`adapter`、`auth`、`benefits`、
`bin`（独立 CLI）、`catalog` / `catalog-sync` / `catalog-write`、`busy`（繁忙度）、
`context-rescue`（422）、`credential-recovery`、`default-effort`、`device-*` 五件套、
`image-gen` / `video-gen`、`loopback`、`off-thinking`、`probe`、`promo`（促销徽章与档位）、
`queue`（6020/6021/6022 措辞）、`shim`、`transfer`（导出/导入）、`upstream`、`web-status`。

### 真实缺口

| # | DSH 模块 | 行数 | 它解决什么 | 我们缺的后果 | 严重度 |
|---|---------|-----|-----------|------------|-------|
| 1 | `dsml-recovery.ts` | 1603 | 模型把 tool call 写进 `delta.content` 而不是 `tool_calls` | 工具调用被当成正文显示，agent 停在那里等一个永不到来的工具结果 | 高 |
| 2 | `markup-diagnosis.ts` | 401 | 诊断同类泄漏（标记/XML 残留在正文） | 只能看到「模型胡说」，看不出是上游格式缺陷 | 中 |
| 3 | `body-report.ts` | 618 | 这次请求**到底发了什么**（各部分字符数） | 计费异常时只能靠猜；我们的 stats 只有总数 | 中 |
| 4 | `windows-acl.ts` | 537 | 给凭据文件加 ACL | 同机多用户环境下 `~/.workbuddy2api` 可被读 | 中 |
| 5 | `oauth.ts` | 449 | 扫码加账号（不依赖桌面端） | 我们只有设备码登录，走浏览器 | 中 |
| 6 | `at-rest.ts` | 856 | 解密桌面端 5.6.0+ 的落盘凭据 | 桥接挂了就没有第二条取凭据的路 | 中 |
| 7 | `tps.ts` | 369 | 实测输出速度 | 选模型时不知道谁快 | 低 |
| 8 | `roster-seen-store.ts` | 356 | 这台机器首次见到某模型的时间（「· N 新模型」） | 目录刷新后看不出哪些是新的 | 低 |
| 9 | `host-heartbeat.ts` | 276 | 宿主心跳文件，供状态 CLI 判断宿主是否活着 | 我们直接探测，够用 | 低 |
| 10 | `cn-gateway.ts` | 146 | 国内网关主机覆盖（issue #220） | 只能改环境变量，且不校验 | 低 |
| 11 | `temp-files.ts` | 84 | 清理生成的媒体临时文件 | `~/.workbuddy2api/media` 只增不减（现在 11 MB / 4 个文件） | 低 |

### 有意不做（写清楚，免得下次又当成缺口）

- **`channel-continue.ts` 自动续跑**：DSH 在被渠道校验拦下后自动再发一次「继续」。我们不自动重发——
  重发会把用户的对话变成「模型自己接着说」，而拦截本身通常是请求体有问题。我们的 `verdict` 会明说
  「改词已经挡住了：不需要自动继续」。
- **`auto-checkin.ts` 自动签到**：只保留手动按钮。自动花积分的边界不变。
- **`at-rest.ts` 的依赖关系**：我们靠 workbuddy2api 桥接拿明文凭据，等于把这一层外包了。
  这不是「不用做」，而是「先接受桥接这个依赖」，所以排在中档。

### 本轮顺带修掉的三处（不在上表）

1. `/health` 硬编码 `0.5.0`，插件已是 0.7.0 → 改为读 `plugin_version.VERSION`。
2. 命名自定义 provider 每次都记 `has no resolvable api_key … will 401` → 插件在 import 时导出
   `WORKBUDDY_SHIM_TOKEN`，config 里只写 `key_env`，token 不出令牌文件。
3. **主链路绕过 shim**：`model.base_url` 原来直连桥接 8790，shim 的改写全部空转。
   改成 8791 后 `shim-events.jsonl` 才有真实流量。


## 十一、v0.8.0：dsml 救援落地（缺口 #1 已关）

上游偶尔把工具调用写进 `delta.content` 而不是 `delta.tool_calls`：用户看到一堆标记，
agent 停在那里等一个永远不会来的工具结果。这一条在第十节里排「高」。

**实现**：`dsml.py`（1,100 行）。扫描器、忽略区（Markdown 围栏、行内代码、CDATA、注释）、
参数解析和流式缓冲移植自 workbuddy2api 的 `src/codebuddy_proxy/dsml_parser.py`（MIT，© Mayer）——
同一个上游，同样的边界情况。**四个闸门**来自 DSH 的 `dsml-recovery.ts`：

1. **见到闭合标签才算数**：没闭合的块是被截断的一轮，不是调用。
2. **名字必须是本次请求声明过的**：没提供的工具不能被"恢复"出来。
3. **没声明工具就不做恢复**：这种请求根本不可能产生调用，连 transformer 都不建。
4. **任何存疑都原样回退**：参数解析失败、名字缺失、与 `tool_choice` 矛盾 —— 整块按文本发出。
   吞掉它，用户就看不到自己少了什么。

第 4 条是为什么 `recover_calls` 在所有拒绝路径上都返回**原始字符串**而不是清理过的版本：
一个悄悄吞文本的检查，看起来和一个通过的检查一模一样。

**接进链路**：`SseTransformer` 夹在 socket 和客户端之间，按行重框、只重新序列化它真正改过的帧；
心跳、`[DONE]`、任何没有文本的帧都按字节透传。被整段扣住的帧直接丢弃而不是发空 delta
（空 delta 在客户端表现为卡顿）。恢复数量写进 `shim-events.jsonl` 的 `dsml` 字段 ——
如果一周都是 0，说明桥接那层已经覆盖，这段就可以删掉；不写计数，它就永远是一段"看起来在工作"的死代码。

**注意一个事实**：桥接（8790）自己也有同一个解析器，所以走桥接的流量早就被恢复了。
我们的这一层只在**直连上游**（shim 现在就是直连）时起作用。这也是为什么要计数。

**验证**：`tests/test_dsml.py` 9 项全过（四个闸门各一项 + 流式跨帧 + 拒绝时透传 + 无标记时字节相同 + 心跳/DONE 存活）；
全量 130 项通过；`plugins validate` 通过；真实流式请求（带 tools 声明）→ 200、2 帧、正文 `收到`、无多余 tool_calls。

顺带把 `scripts/sync_plugin.py` 收进仓库：改完 Python 不同步，跑着的 shim 还是旧副本，
所有修复都像没生效 —— 这轮踩过一次，不该再踩。

## 十二、v0.9.0 · 对等收口：网关、迁移、可观测

这一轮补的是"能用但不完美"的那几处，以及把此前散落的诊断能力收进仓库。

| 上游 | 本插件 | 等价点与刻意差异 |
|---|---|---|
| `cn-gateway.ts` | `cn_gateway.py` + `hermes workbuddy gateway` | 闭集允许名单（按**可注册域**：`copilot.tencent.com` / `tencentbuddy.com` / `workbuddy.cn` / `codebuddy.cn`）；非空非法值**必须报原因**而不是静默回落；`WORKBUDDY_CN_BASE` 与设置文件走同一个 `resolve()`，CLI 与插件不会各说一套。实测四主机均应答（`--probe` 全 ✓，404 即"连上了"） |
| `transfer.ts` | `transfer.py` + `hermes workbuddy transfer` | 数组格式 + `{accounts/data/records}` 按**名字**认包装；错误带"第 N 项"并说出实际形状；`*_raw` 丢弃、`auth_raw` 保留；预览只回脱敏字段；区域闸门**正向命中**才导入；`expiresAt` **不编造**（桥接只存相对秒数，编一个绝对时刻会在凭据早已过期时给出有效未来时间）；导入后**回读确认** |
| `body-report.ts` | `body_report.py` | 只统计字符数/角色/条数，**不读也不回任何消息文本**，所以报告能直接贴 issue |
| （凭据安全，无对应模块） | `acl.py` + `hermes workbuddy acl` | 目录先 `/inheritance:r` 再 `grant:r` 本人，然后逐文件收紧，最后**回读**宽泛授权为 0、凭据仍可读（只做布尔判断，不打印内容） |
| `tps.ts`（部分） | `shim stats` 的 `speed` / `body` / `growth` | 中位与**最慢一成**（p10）都给，单请求耗时单列；体量突增单独计数 |
| `catalog-sync` 的新模型徽章 | `roster_seen.py` | 按 `first_seen` 落盘判定"新"，**不按 roster 位置猜**；首跑整表记 baseline（哨兵 0），避免第一次就把所有模型标成新的 |

### 登录二维码（无上游对应，本地编码）

`qr.py` 是**纯标准库**的 QR 编码器（byte mode、EC-M、版本 1–10、四惩罚规则选掩码），
登录时把 `verification_uri` 渲染成终端二维码 + PNG。零第三方依赖是硬约束，
校验用的 `zxing-cpp` / `segno` 只进临时 venv，不进插件。

> 这轮最值得记住的教训：第一版格式信息 15 位**位序写反**了，图看着完全正常，
> 自己写的 8 项测试（BCH 自校验、RS 零校验子、payload 往返）全过，zxing 却答
> `NO BARCODE`——测试和编码器共享同一个错误假设。修好后补了一条锚点测试：
> 把 ISO/IEC 18004 表 C.1 的 8 条 M 级格式串硬编码进 `tests/test_qr.py`。
> **凡是对外标准产物，"我的测试过了"不算验证。**

### 明确不做（架构差异，不是欠债）

| 上游 | 为什么不做 |
|---|---|
| `context-rescue.ts` | 它靠宿主自己的 `compaction/start…end` 事务，按"装得下的分块"折叠历史；Hermes 不向插件开放压缩服务。能做的最多是"识别上游上下文溢出 400 后给出可执行提示"，那已经不是同一件事，所以记为**非目标**而不是标"已补" |
| `channel-continue.ts` | 11128 后自动继续：方案 A 需要往宿主历史注入一轮（Hermes 无此 hook）；方案 B 在 shim 里追加 user 轮再拼接 SSE，会让会话**永久缺一轮**，且一旦出现 `tool_calls` 分片，调用与结果就落进两个请求。两个都不做，等计数器证明值得再谈 |
| `at-rest.ts` / `windows-acl.ts` / `turing-sdk.ts` | 解密桌面端凭据、设备指纹：桥接已经替我们做完，重复实现等于两套凭据通道 |

## 十三、逐模块审计（2026-11-22）：是不是一比一

上游 `src/*.ts` 共 **54 个模块 / 42,379 行**。按"能不能用、差在哪"分类：

| 分类 | 模块数 | 代码量 |
|---|---|---|
| 等价 | 32 | 26,894 行（63.5%） |
| 部分 | 11 | 9,242 行（21.8%） |
| 不适用（架构差异，不该复刻） | 7 | 5,220 行（12.3%） |
| 缺失 | 4 | 1,023 行（2.4%） |

**结论：不是一比一。** 差的是 3 个小的 + 1 个架构的，不是"看着像"的差距。

### 缺失（4）

| 模块 | 作用 | 判断 |
|---|---|---|
| `native-modality.ts` (160) | 逐模型**原生**多模态表（上游 catalog 的 `supportsImages` 是平台声明，不是模型能力） | 可做，小。我们现在只有平台声明 + 人工 override，所以 UI 会写"未核验" |
| `temp-files.ts` (84) | 生成媒体的临时目录清理（issue #174） | 可做，小。`~/.workbuddy2api/media` 目前只增不减 |
| `context-rescue.ts` (300) | 上下文溢出救援，按"装得下的分块"调宿主压缩 | **架构性**：需要宿主 `compaction/start…end`，Hermes 不向插件开放 |
| `channel-continue.ts` (479) | 11128 后自动"继续"一次 | **有意不做**：方案 B 会让会话永久缺一轮，且 `tool_calls` 分片时调用与结果会落进两个请求 |

### 部分（11）：能用，但没对齐

| 模块 | 差在哪 |
|---|---|
| `web-status.ts` (2641) / `status-paths.ts` (2341) | 我们有 32 条路由，但没逐条对齐上游的设置项与状态字段 |
| `adapter.ts` (1878) | provider 侧只做了能力/上下文映射，没有上游的 pi-ai 适配层（Hermes 自带运行时，不需要） |
| `device-profile/state/token.ts` (915) | 三档身份做了，token 只读文件、不做上游的状态机 |
| `markup-diagnosis.ts` (401) | `dsml.py` 有恢复和计数，缺"诊断报告"那一层 |
| `credential-recovery.ts` (154) | `pool.py` 有 401 冷却，缺"两种 401 分别怎么修"的判别 |
| `catalog-write.ts` (220) / `catalog-sync.ts` | 有 `sync_model_settings` 回写，缺"修复陈旧保存目录"的逻辑 |
| `tps.ts` (369) | 有 `bps`/`ms` 统计，不是上游那种测速排名 |

### 不适用（7）

`auth.ts` / `at-rest.ts` / `turing-sdk.ts`（凭据解密与设备 token，桥接已做）、
`oauth.ts`（登录走桥接 device flow）、`pi-ai-runtime.ts`（Hermes 自带运行时）、
`host-peers.ts`（DSH 宿主的 atomic-write / home-paths peer 依赖）、`dsh-llm-augment.d.ts`（类型声明）。

### 等价（32）

`upstream` `index` `shim` `dsml-recovery` `image-tool` `image-gen` `video-tool` `video-gen`
`promo` `benefits` `probe` `busy` `catalog` `account-pool` `account-pool-run` `account-pool-store`
`auto-checkin` `auto-checkin-store` `bin` `body-report` `cn-gateway` `transfer` `roster-seen-store`
`off-thinking` `queue` `default-effort` `loopback` `host-heartbeat` `device-id` `device-salt`
`windows-acl`（方向为收紧）`version`

## 十四、直连 WorkBuddy：把凭据拿回来（第一步）

目标：**不依赖外部桥接**，Hermes 自己直连 WorkBuddy、直接花 WorkBuddy 的积分。

### 依赖面到底有多大（实测，不是估计）

| 环节 | 谁在做 | 结论 |
|---|---|---|
| 聊天请求 | `shim.py` 一直直连 `copilot.tencent.com` | 早就不需要桥接 |
| 模型目录 | 桥接 `/v1/models`（CLI 通道 35 个） | 可去掉：我们自己的 `upstream.roster()` 直连能拿 58 个 |
| 签到 / 积分 / 账号列表 | 桥接 `/v1/checkin`、`/admin/api/accounts` | 可去掉：上游端点已有 |
| **token 从哪来、过期怎么续** | 桥接解密并缓存到 `~/.workbuddy2api/accounts/*.json` | **唯一真依赖 → 本轮解决** |

### 契约不是猜的

桥接源码在本机（`~/.workbuddy2api/src-wo2a/src/codebuddy_proxy/`）。续期就是一次 POST
（`codebuddy_client_demo.py:_refresh_locked`）：

```
POST {endpoint}/v2/plugin/auth/token/refresh
X-Product-Code: codebuddy / X-IDE-Type: vscode / X-IDE-Version: 1.70.2
X-Product-Version: 4.10.33259736 / X-Machine-Id / X-User-Id
X-Refresh-Token: <refreshToken> / X-Domain / X-Auth-Refresh-Source: plugin
body: {}
→ {data: {data: {accessToken, refreshToken, expiresIn, ...}}}
```

国内 `https://copilot.tencent.com`，国际 `https://www.codebuddy.ai`，`auth_prefix` 都是 `/plugin`。

### 实现：`credentials.py` + `hermes workbuddy credentials`

| 能力 | 说明 |
|---|---|
| `seed()` | 首次从桥接**已解密**的文件导入一次（只读），之后只认自己的 `direct-accounts.json` |
| `refresh()` | 按上面那份契约续期；成功写回，**失败保留旧 token 并记录原因** |
| `needs_refresh()` | 到期时间只用来**提前**续期；真正的判据是 401 |
| `active()` | 按区域挑账号；到期前自动续期 |
| 权限 | 存储文件写完立刻 `acl.harden()`；`describe()` 只出账号 id / 区域 / 到期时间，**永不含 token** |

接入点：`upstream.credential_for_region()` / `active_credential()` / `regions_with_accounts()`
优先读自有存储（返回里带 `source: "direct"`），桥接文件降为兜底。
`shim.py` 收到 **401/403 会先续期再重试一次**（第二次 401 原样交给调用方）。

### 实测

```
hermes workbuddy credentials            → 国内 4 个，最近续期 11-22 12:42
hermes workbuddy credentials --refresh  → 续期成功 4/4（真实调用，不花积分）
请求走 8797 独立实例                    → credential source: direct, HTTP 200, 模型回 "ok"
tests/test_credentials.py               → 9 项 / 32 断言（含 URL/头/POST 契约与 ACL）
```

### 还没做的两步

| 步骤 | 内容 | 量级 |
|---|---|---|
| 第二步 | 目录 / 签到 / 积分 / 账号列表改直连（聊天与凭据已不依赖桥接） | ~200 行 |
| 第三步 | 自己的登录（浏览器授权 + 轮询），从此不需要"先装桥接再点登录" | ~250 行 |

代价：续期接口是厂商内部约定，变了就断——但有第三步之后，重新授权一次即可恢复。

## 十五、直连第二步：签到、余额、账号列表（2026-11-22）

第一步拿回了 token，这一步把**其余三个还走桥接服务的读取/写入**改成直连。

| 能力 | 之前 | 现在 | 上游契约 |
|---|---|---|---|
| 签到状态 | 桥接 `/v1/checkin-status` | `upstream.checkin_status()` | `POST /v2/billing/meter/checkin-activity-status` |
| 签到 | 桥接 `/v1/checkin` | `upstream.checkin()` | `POST /v2/billing/meter/daily-checkin` |
| 单账号签到 | 桥接 `/admin/api/accounts/{id}/checkin` | `upstream.checkin(credential)` | 同上 |
| 账号列表 | 桥接 `/admin/api/accounts` | `credentials.load()`（含 `set_active` 标记） | 本地 |
| 余额 | 已是直连（`_billing_snapshot`） | 枚举改为自有存储 | `POST /v2/billing/meter/get-user-resource` |

### 两个实测出来的细节

1. **上游状态端点的 `data` 与桥接归一化后的形状完全一致**（`today_checked_in` /
   `streak_days` / `daily_credit` / `today_credit` / `total_credits` / `checkin_dates` /
   `week_progress` …），所以直连实现只是转发，不需要再映射一层。
2. **「今天已签到」是 400 + `code:10001`**（`今天已签到，请明天再来`），不是 200。
   把它报成失败会让每天的第一次调用看起来像坏了，所以 `checkin()` 把它当**幂等成功**：
   回 `ok: True, checked: True, already: True`。

### 失败姿态

每个直连入口都保留桥接兜底：直连失败（无凭据 / 上游异常）才回落到桥接的 HTTP 接口。
所以迁移过程中任何一步没通，功能都还在，只是又走回桥接。

### 实测

```
hermes workbuddy checkin      → 今日：已签｜连续 33 天｜累计 3300
hermes workbuddy accounts     → 4 个账号（source: direct）
hermes workbuddy credentials  → 国内 4 个，最近续期 11-22 12:42
bridge.credits()              → total 16930.56，4 行
tests/test_direct.py          → 8 项 / 24 断言（含"已签到算成功"与"池里永不含 token"）
```

### 仍然依赖桥接的部分（第三步）

| 项 | 为什么还依赖 |
|---|---|
| 登录（`start_login` / 轮询） | 需要自己的授权流程（浏览器 device code），否则新账号仍要"先装桥接再点登录" |
| 桥接设置（`auto_checkin` / 429 冷却） | 是桥接自己的开关；直连之后这些语义由插件承担，尚未迁移 |

## 十六、直连第三步：自己的登录（v0.10.0）

至此**桥接不再参与任何功能路径**：聊天、token、续期、签到、余额、账号列表、登录全部直连。

### 契约（同样读自桥接源码，不是猜的）

```
1) POST {endpoint}/v2/plugin/auth/state?platform=VSCode
   → {data:{data:{authUrl, state}}}        把 authUrl 给用户（终端二维码也用它）

2) GET  {endpoint}/v2/plugin/auth/token?state=<state>
   → {data:{data:{accessToken, refreshToken, expiresIn, domain}}}

3) GET  {endpoint}/v2/plugin/login/account?state=<state>   Authorization: Bearer <token>
   → {data:{data:{uid, uin, nickname, ...}}}
```

三步都带 `X-Domain` 与 `X-No-Authorization/X-No-User-Id/X-No-Enterprise-Id/
X-No-Department-Info: true`（前者标识租户域，后者说明"这次请求本身不需要鉴权"）。

### 三条设计约束

| 约束 | 原因 |
|---|---|
| 一个截止时间覆盖两个轮询阶段 | 否则会出现"token 拿到了但账号信息还在转"的无限等待 |
| 没有 `uid` 不算登录成功 | 只有 token 没有账号信息时，凭据落盘也只是一份不能用的 token（账单与对话都要 uid） |
| 写入走 `credentials.save()` | 与续期共用同一个文件、同一套权限收紧，不存在第二份凭据文件 |

### 落地位置

- `login.py`：`begin()` / `wait()` / `save()` / `login()`
- `hermes workbuddy login [--backend cn|global] [--timeout 300] [--no-wait]`：
  打印链接 + 终端二维码 → 轮询 → 落盘（直连失败才回落桥接的 job 接口）
- 桌面卡片 `/accounts/login`：同样先走直连，用一个内存 job 表满足卡片的轮询
  （进程内任务，重启即失效——登录本来就是一次性动作）

### 实测

```
login.begin('domestic')        → ok, auth_url host copilot.tencent.com, state 36 字符
hermes workbuddy login --no-wait → 打印链接 + 二维码（zxing 解码确认是 copilot 登录 URL）
tests/test_login.py            → 9 项 / 28 断言（含"没 uid 不算成功"、共用一个截止时间）
```

**唯一没法自动化的一步**：真实登录需要在浏览器里点"确认"。代码路径用假的 HTTP 层
覆盖到每一步，但"人点确认 → 账号落盘"这一跳只能真做一次。

### 仍然保留的桥接接触点（都不是功能路径）

| 接触点 | 性质 |
|---|---|
| `hermes workbuddy start/stop/restart` | 桥接进程管理，直连后已非必需，保留给还在用桥接的机器 |
| 桥接设置（`auto_checkin` / 429 冷却） | 桥接自己的开关；直连后这些语义应由插件承担，尚未迁移 |
| 各直连入口的兜底 | 直连失败才回落桥接——迁移期的安全网，不是依赖 |

### 决定性的验证：把桥接停掉再全量试一遍

只声明"不依赖桥接"是不够的，所以直接把 8790 停掉，然后逐项使用（2026-11-22 实测）：

```
bridge before: True
stop → 8790 不通
✓ 凭据（自有存储）        source=direct id=100000000001
✓ 签到状态               已签=True 连续=33 累计=3300
✓ 账号列表                4 个，source=direct
✓ 余额                   合计 16904.3
✓ 模型目录                58 个模型
✓ 聊天（8791 → 上游直连）  模型回 'OK'
→ 桥接已恢复
```

六条功能路径在桥接**完全停掉**时全部可用，其中包括一次真实的对话请求。

## 十七、补齐上游缺口 + 彻底解耦（v0.11.0）

上一节列出的"缺失 4 / 部分 11"里，**能做的全部做完了**，只剩两个架构性非目标。

### 补齐的模块

| 上游 | 本插件 | 关键规则（都来自上游源码） |
|---|---|---|
| `native-modality.ts` (160) | `native_modality.py` | 平台 `supportsImages` **不是**模型能力（线上 15/16 国内模型都写 true，含纯文本模型）。精确 id 表：`multimodal` 才预勾选，`text` 明确关闭，`unknown` **保留原判断但标未核验**；平台 `false` 有一票否决权；`auto`/`default-model` 是路由器不是模型；`hy4-preview` 的 `text` 结论**不许**被 GA 的 `hy4free`/`hy4std` 继承 |
| `temp-files.ts` (84) | `temp_files.py` | 每个目录保留最新 **20** 个（按 mtime，不按文件名），只碰 `.png/.mp4`，挂在**写入**上而不是启动时，所有失败吞掉 |
| `auto-checkin.ts` (323) + store (148) | `auto_checkin.py` | **默认关闭**；企业/教育账号直接跳过；先读状态再决定写；POST 成功不算数，必须状态端点确认；一天一次按账号落盘 |
| `credential-recovery.ts` (154) | `credential_recovery.py` | 401 有两种修法：**另一个账号实测可用**就建议换号（只读探测、绝不自己切）；没有别的账号才建议重新登录；都探测失败就如实说 |
| `markup-diagnosis.ts` (401) | `dsml.py` 的 `markup_seen` / `rejections` + `shim-events.jsonl` 的 `markup` | 只统计"看到几次 markup / 恢复几次 / 拒绝原因"，**不保存任何正文** |
| `tps.ts` (369) | `shim stats` 的 `tokens` / `tps` | 从末尾 usage 帧取 `completion_tokens` 除以耗时；没有 usage 就是 `null`（不拿字节数冒充 token 数） |
| `account-pool` 的 429 换号 | `shim.py` + `upstream.rotate_credential()` | 429 换一个账号重试**一次**；没有别的账号就把 429 原样交出去，不假装换过 |

顺带修了一个真 bug：`daily_done.root()` 硬编码 `$HOME`，导致测试会往用户真实存储里写记录、
第二次运行又被残留状态绊倒。现在 `WORKBUDDY_STATE_DIR` 优先。

### 实测

```
native_modality: glm-5.2=text  kimi-k3-1=multimodal  auto=router  新 id=unknown
平台否决:        kimi-k3-1 + 平台 false → 不预勾选
temp prune:      25 个 png → 删 5 留 20，.txt 不动
auto_checkin:    默认关 → 开启 → 已签账号报 already → 第二次是空操作 → 企业账号跳过
recovery:        换号有据 / 独自一人建议重登 / 都探测失败就如实说
tps:             真实请求 → tokens=1, tps=1.0, ms=1004
429 换号:        rotate 到另一个账号（source=direct）
tests/test_parity_gaps.py → 15 项 / 44 断言
```

### 现在的对等账

| 分类 | 之前 | 现在 |
|---|---|---|
| 等价 | 32 | **38** |
| 部分 | 11 | **5**（`web-status`/`status-paths` 的设置面、`adapter` 的运行时胶水、device 三件套的状态机、`catalog-write` 的陈旧目录修复） |
| 不适用 | 7 | 7 |
| 缺失 | 4 | **2**（`context-rescue`、`channel-continue`，都是架构性非目标） |

剩下的"部分"全部是**界面/状态面**的完整度，不是功能缺口：设置卡片比上游少若干字段、
设备状态机比上游浅。要 100% 逐字段对齐需要把上游的 `web-status` 2641 行逐条搬，
收益是"设置项更全"，不影响任何一条请求路径。

## 十八、收口"部分"项（v0.12.0）

### 1. 目录修复（上游 issue #114/#115）

保存下来的模型目录会漂移。`catalog.repair()` 用**实时名册**覆盖它，并说清改了什么：

```
hermes workbuddy models --refresh
→ 目录已对齐实时名册：58 个模型，新增 0、下架 11
  下架：default、glm-4.7、glm-5.0、glm-5.1、glm-5v-turbo、hunyuan-2.0-thinking
```

快照落在 `~/.workbuddy2api/catalog-live.json`，`load()` 会优先读它。**不是静默重写**：
新增/下架都列出来，否则用户无法判断"模型不见了"是自己选错还是上游下架。

### 2. 图片能力：一条规则，三个面

之前平台标记在三个地方各判一次（`catalog.resolve` 的展示、`merge_with_bridge`、
provider 的能力表），现在统一走 `native_modality.image_default_for()`：

| 面 | 之前 | 现在 |
|---|---|---|
| CLI `models` 的 `img=y/n` | 平台 `supportsImages` | 原生模态表（`n` 表示文档说读不了图） |
| roster 行 | 平台标记 | 同上，未知 id 标 `n` 且可手勾 |
| provider 能力表 | 平台标记 | 同上，`unknown` 不预勾选（与上游 `imageDefaultFor` 一致） |

### 3. 设备状态读数（上游 device-state.ts）

`device.state()` / `hermes workbuddy device` 现在给出：档位、盐状态、令牌状态与
**剩余寿命**、以及"下一步该做什么"。只输出状态，永不输出令牌字节。

```
档位：派生档（派生 id）
盐：ok｜<state>/.workbuddy-device.json
token：absent｜—
下一步：派生档在用：缺真实令牌时这是正常状态
```

### 4. 逐包余额 + 首字延迟

- `_billing_snapshot()` 增加 `package_rows`：包名、剩余、到期毫秒、是否月包
  （实测 82 个包 → 只列有余额的前 12 个）
- `shim-events.jsonl` 增加 `ttft_ms`（首字延迟）与 `tokens`/`tps`；实测
  `ttft_ms=967, tokens=1, tps=1.0`

### 5. 设置面审计：102/147 字段（69%）

把上游 `status-paths.ts` 的 27 个 `WorkBuddyWeb*` 接口逐字段与我们的实现比对
（camelCase ↔ snake_case 归一后）：

| 缺口类别 | 例子 | 性质 |
|---|---|---|
| 池选择元数据 | `targetModelId`、`memberAccountIds`、`orderAccountIds`、`excludedBy` | 界面解释"为什么这个账号没被用"，不影响请求路径 |
| 探测元数据 | `retryAtMs`、`retrySource` | 429 恢复时间展示 |
| 其余 | 基本已覆盖 | — |

**结论**：剩下的"部分"是**界面解释力**，不是功能缺口。要做到逐字段 100%，
需要把上游 `web-status.ts`（2641 行）的设置面整段搬过来——收益是卡片更详细，
成本是几千行 UI 代码。这一项记为**已知差距**，而不是"已补"。

## 十九、设置面推到 100%（v0.13.0）

上一节把设置面记为 69%（102/147）。这一节把它推到了 **147/147（100%）**。

### 做法：不是搬 2641 行，而是补"具名块"

上游卡片读的是一组具名结构（`WorkBuddyWebPool`、`WorkBuddyWebPoolAccount`、
`WorkBuddyWebCheckin`、`WorkBuddyWebCredits`、`WorkBuddyWebCreditPackage`、
`WorkBuddyWebAccount`、`WorkBuddyWebAccountCredit`、`WorkBuddyWebModel`、
`WorkBuddyWebPoolModel`、`WorkBuddyWebTpsResult`、`WorkBuddyWebRecovery`、
`WorkBuddyWebProbeResult`）。缺的不是数据，是**这些名字**。

新增 `dashboard/status_fields.py`：从我们已有的数据拼出这些块，挂在 `/status` 的
`web` 键下，`snake_case` 的旧字段原样保留（我们自己的代码还在用）。

### 三条纪律

| 纪律 | 实现 |
|---|---|
| **字段在，语义在** | 取不到就给 `None` 并在 `*Source` 里说明来源；`probe.retryAtMs` 永远是 `None` + `retrySource: "unknown"`，因为卡片不该为了填字段去花积分探测 |
| **一个 builder 失败不影响整页** | 每个块都包在 `_safe()` 里，卡片是只读展示，不该因为一个字段 500 |
| **不猜 id** | 池成员记的是桥接时代的 `acct_<sha256>`，直连后我们的 id 是 `uin`。两者之间**没有可推导的映射**，所以 `pool.reconcile()` 直接丢掉认不出来的成员并说明"请重新勾选"，而不是留一堆永远匹配不上的成员（表现为"勾了却不参与轮换"） |

### 顺带修的真问题

`shim.state_dir()` 走的是 `bridge.accounts_dir()`，而后者优先返回**遗留的**
`~/.workbuddy2api/accounts`，忽略 `WORKBUDDY_STATE_DIR`——测试会读到用户真实的事件文件
（于是断言里出现别人的 84 tok/s）。`tps_block` 现在显式优先 `WORKBUDDY_STATE_DIR`。

### 实测

```
字段覆盖：147/147 = 100%（27 个接口，camelCase↔snake_case 归一后逐字段比对）
account 块：{'id': '100000000001', 'accountName': '账号B', 'domain': 'www.codebuddy.cn',
            'source': 'direct', 'selected': True, 'tokenExpiresAtMs': 1797741762000}
tps 块：    {'tokensPerSecond': 84.3, 'outputTokens': 507, 'elapsedMs': 6015, ...}
recovery：  {'usableAccount': {'accountId': '100000000002', 'accountName': '账号A'},
            'reloginRequired': False}
pool：      旧成员 4 个 → 认不出来 → 已移除并提示重新勾选；effective 回落为当前账号
tests/test_status_fields.py → 9 项 / 49 断言
```

### 这一项的性质

字段齐了，但**卡片 UI 本身**（`desktop/plugin.js`）还是我们自己的设计，不是上游
browser bundle 的逐像素复刻——上游那一半是 `client/`（约 2.4 万行 React）。
"设置面 100%" 指的是**后端字段**，不是像素。这一条写在这里，免得以后被读成"UI 也一样了"。

## 二十、v0.13.0 后的复刻对账（2026-11-22）

问的是"是否一比一"。分三层回答，因为三层结论不同。

### 第一层：宿主/后端半边（`src/*.ts`，54 个模块 / 42,380 行）

| 分类 | 模块数 | 代码量 |
|---|---|---|
| 等价 | **44** | 34,551 行（81.5%） |
| 部分 | **3** | 4,728 行（11.2%） |
| 不适用 | **5** | 2,322 行（5.5%） |
| 缺失 | **2** | 779 行（1.8%） |

**部分的 3 个**

| 模块 | 差在哪 | 为什么可以接受 |
|---|---|---|
| `auth.ts` (2449) | 我们自有凭据存储 + 续期 + id 派生；**不做 DPAPI 解密** | 解密是"从桌面端拿 token"的手段，我们改走"自己登录一次"。语义等价，路径不同 |
| `adapter.ts` (1878) | 只做 provider 能力映射，没有 pi-ai 适配层 | Hermes 自带运行时，那层胶水在这里没有对应物 |
| `markup-diagnosis.ts` (401) | 有 `markup_seen` / `rejections` 计数与事件字段，**没有独立诊断报告模块** | 数据齐了，报告层未单独成模块 |

**缺失的 2 个**：`context-rescue.ts`（需要宿主压缩事务，Hermes 不开放）、
`channel-continue.ts`（方案 B 会让会话永久缺一轮）。

**不适用的 5 个**：`at-rest.ts`、`turing-sdk.ts`（厂商加密存储与设备令牌）、
`host-peers.ts`（DSH 宿主 peer 依赖）、`pi-ai-runtime.ts`（Hermes 运行时）、
`dsh-llm-augment.d.ts`（类型声明）。

### 第二层：界面半边（`src/client/`，20,862 行 React）

我们的 `desktop/plugin.js` 是 **2,715 行手写**（不能写 JSX）。功能对应
（状态条 / 面板 / 账号池 / 签到 / 登录 / 设置 / 命令面板），后端字段 147/147 对齐，
**但不是逐像素复刻**：布局、交互细节、动效都是我们自己的设计。

### 第三层：测试（上游 `tests/` 72,032 行）

我们是 **4,512 行 / 16 个文件**。覆盖的是"踩过的坑"（DSML 四闸门、QR 标准一致性、
凭据续期契约、区域闸门、幂等签到…），不是上游那种逐模块全量覆盖。

### 结论

**功能面接近一比一，整体不是一比一。**

- 请求路径、账号、凭据、签到、余额、目录、迁移、媒体、网关、登录：**等价**
- 三处**语义等价但实现不同**（凭据、登录、设备），这是刻意的：我们用"自己登录一次"
  换掉了"解密厂商存储"
- 界面是**功能等价、像素不同**；测试是**重点覆盖、不是全量覆盖**

任何人说"一比一复刻完成"时都应该带上这三层限定，否则就是在拿后端的对齐去暗示整包的相同。

## 二十一、宿主插槽对照（2026-11-22 实测）

上游在 DSH 里注册 9 个插槽。Hermes 的桌面插件没有通用插槽机制，只有一组固定的贡献点，
所以逐个对照，结论写在下面。**证据来自 Hermes 自己的类型定义**，不是猜的：

- `apps/desktop/src/contrib/plugin.ts` 的插件上下文：`register` / `registerMany` /
  `registerSettingsPage` / `rest` / `socket` / `notify` / `os` / `pet` / `storage` /
  `files` / `preview` / `runAction` 等 21 项，**没有任何 slot 注册 API**。
- `apps/desktop/src/contrib/types.ts` 的 `Contribution`：`area` 决定落在哪，可用的 area
  是 `panes` / `routes` / `statusBar.left` / `statusBar.right` / `titleBar.*` /
  `layouts` / `palette`，**没有 composer dock，也没有 input 内的锚点**。

| 上游插槽 | Hermes 对应 | 状态 |
|---|---|---|
| `settings.section` | `registerSettingsPage` | 已复刻（卡片本体） |
| `sidebar.settings` | `registerSettingsPage`（同一页，侧栏据此列条目） | 已复刻 |
| `settings.section.icon` | 随 settings page 一起给图标，无独立插槽 | 等价 |
| `sidebar.panellist` | `panes`（`data.placement: 'right'`） | 已复刻（右侧 pane） |
| `main` | 不是插槽，是 React 根 | 不适用 |
| `shell.quota-notice` | **无对应**：Toast 归宿主所有，插件不能替换 | 宿主限制 |
| `conversation.composer.dock` | **无对应**：输入框区域不开放 | 宿主限制 |
| `conversation.input.right` | **无对应**：同上 | 宿主限制 |
| `conversation.input.model.label` | **无对应**：模型选择器归宿主 | 宿主限制 |

### 三个真正的宿主限制，以及替代做法

1. **`conversation.composer.dock`**（上游在输入框下方挂积分条）
   Hermes 不开放输入框。已在 `statusBar.right` 放常驻 chip（`chip` 贡献点），
   把同一份余额/签到信息放在状态栏，并在右侧 pane 里给完整面板。
2. **`conversation.input.right`**（上游在输入框右侧挂快捷入口）
   改由命令面板（`PALETTE_AREA`）承载：`workbuddy.checkin` 等条目，
   键盘可达，比挤进输入框更符合 Hermes 的交互模型。
3. **`conversation.input.model.label`**（上游在模型名旁加倍率角标）
   Hermes 的模型选择器归宿主，插件改不了它的 DOM。倍率改在卡片与 pane 内显示。

### `shell.quota-notice` 为什么不做

上游自己的注释记了这次否决：接管这个链式插槽不会"装饰"宿主的 Toast，
而是**整体替换**它——宿主那条通用警告就不再渲染。上游实测后放弃，改在对话内补充一句。
Hermes 的额度提示同理归宿主，插件不抢。

### 结论

9 个插槽里，5 个已对应/不适用，**4 个是宿主限制**（截图记的"三个"指前三个输入框相关的，
`quota-notice` 属于上游自己也放弃的那一类）。没有一个是"忘了做"。

## 二十二、脱离桥接（2026-11-22 实测）

### 先回答一个架构问题：DSH 那个插件直连吗？

**是，完全直连。** 在 `lib/index.js` 里检索：

| 关键词 | 命中 |
|---|---|
| `8790` / `workbuddy2api` / `codebuddy_proxy` | **0** |
| `copilot.tencent.com` | 3 |

它自己持有凭据、自己调上游，从不 spawn 任何代理进程。所以"复刻"的正确形态
就是零桥接——我们之前那个 8790 不是复刻需要的，是历史包袱。

### 改了什么

原来有 5 类读路径要走桥接，现在全部自建：

| 路径 | 原来 | 现在 |
|---|---|---|
| 模型目录 | `bridge.models()`（23 个） | `upstream.roster()`（**68 个**） |
| 账号列表 | `bridge.accounts()` | `upstream.accounts_view()` |
| 签到 | `bridge.checkin_account()` | `upstream.checkin_account()` |
| 切账号 | `bridge.activate_account()` | `upstream.activate_account()` |
| 状态页 | 桥接不在就整块跳过 | 直连，与桥接无关 |

顺带一个反直觉的结果：**去掉依赖后能力变强了**。上游 app 通道比 CLI 通道
暴露更多模型（68 vs 23），桥接只转 CLI 通道。

### 现在还依赖桥接的只剩两类

1. **进程管理**：`ensure_running` / `stop` / `bridge_state` —— 这是"要不要跑那个
   进程"本身，脱离后自然无意义。
2. **扫码登录**：`start_login` / `login_job` —— 这是设备授权流程，需要自建
   OAuth device flow 才能脱离；`login.py` 已有 9.6KB 基础。

其余 `bridge.*` 调用（`_account_files`、`accounts_dir`、`credits`、
`_local_settings`）都是**读本地文件**，不需要进程在跑，不算真依赖。

### 验证方式（桥接真的停着）

`hermes workbuddy stop`，确认 8790 无监听、`bridge.is_up() == False`，然后：

```
models 68 | roster 68 | accounts 4 | checkin_status ok | benefits ok
POST /v1/chat/completions -> 200, 流式 "OK"
workbuddy status -> 4 账号 / 设置 True / 余额 / 连签 52 天
20/20 测试套件通过
```

CLI 的桥接提示也改了：`未运行（不影响模型与账号，插件直连上游）`。

### 一个测试上的坑

改成自建后，`test_pool.py` 和 `test_daily_done.py` 一共 13 处 `patch(bridge, ...)`
失效——它们注入的是旧调用点，断言本身没问题，是注入点过时了。全部改指
`upstream.*`。新增 `test_core_paths_never_need_the_bridge_process`，把"零桥接"
从巧合变成契约：让 `bridge.accounts` / `bridge.models` 抛异常，池子、模型目录、
状态摘要仍须给出答案。
