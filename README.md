# Hermes WorkBuddy Connect

把 **WorkBuddy（国内版 / 国际版）** 的模型、账号池、积分与签到接入 [Hermes Agent](https://hermes-agent.nousresearch.com/)。
装上之后，`--provider workbuddy`（或 `/model` 里选 **WorkBuddy**）就能用 WorkBuddy 桌面版里已登录的模型，
不需要 API Key、不需要手动起代理、不需要装第二个插件。

> 定位与 [`dsh-connect-workbuddy`](https://github.com/dingminhua/dsh-connect-workbuddy)（DeepSeek Harness 插件）相同，
> 但为 Hermes 重新设计：**直连上游、进程内 shim**、**能力元数据随上游刷新**、**账号/积分/签到暴露成 agent 工具**。

---

## 为什么不再需要桥接

WorkBuddy 的网关只接受它自己的官方客户端，普通 OpenAI 适配器连不上。早期版本靠
[`workbuddy2api`](https://pypi.org/project/workbuddy2api/) 这个外部进程做协议改写，
v0.5.0 起改成了**进程内 shim**（`shim.py`），外部进程那层已经删除（提交 `78b7f76`）。

现在的路径：

```
Hermes provider ──▶ shim 127.0.0.1:8791（插件进程内）──▶ copilot.tencent.com / workbuddy.ai
```

`shim.py` 做三件事：

* **协议面**：同时提供 OpenAI / Anthropic / Responses 三种协议；
* **改写**：渠道校验句式、`off` 档位拦截、排队码措辞、真实输入置底（见下文「自建 chat 通道」）；
* **托管**：会话开始时自动拉起，不需要 `uv`，不污染 Hermes 环境，也没有第二个进程要看守。

账号、签到、余额、成长中心由插件自己直连上游（`upstream.py`），不再经过任何中间层。

## 安装

```bash
# 1) 安装插件（Git 安装，或把仓库放到 $HERMES_HOME/plugins/hermes-workbuddy-connect）
hermes plugins install <owner>/hermes-workbuddy-connect

# 2) 启用
hermes plugins enable hermes-workbuddy-connect
```

启用后第一次加载会**自动**把内置的 provider 半边写到
`$HERMES_HOME/plugins/model-providers/workbuddy/`，所以不需要第二次安装。

## 快速开始

```bash
hermes workbuddy doctor          # 端口 / 账号目录 / shim 健康
hermes workbuddy start           # 启动 shim（已运行则复用）
hermes workbuddy login           # 发起设备登录（--backend global 为国际版）
hermes workbuddy status          # 账号、积分、签到、429 设置
hermes workbuddy models glm      # 模型 + 上下文 + 积分倍率
hermes workbuddy models --vision kimi-k3-1=off   # 关掉某个模型的图片输入

hermes chat -q "你好" --provider workbuddy -m deepseek-v4-flash
```

> 工具是随会话加载的：**装好/升级后新开一个会话**（或 `hermes gateway restart`）才能看到最新工具与参数。

账号登录也可以直接用图形界面：状态栏胶囊或右侧 WorkBuddy 面板。

## 桌面卡片（Hermes Desktop）

插件同时带一个 **desktop 半边**：状态栏右侧的积分胶囊 + 一个 WorkBuddy 面板。

* **状态栏胶囊**：`● WB 3,100` —— 圆点表示登录状态（绿=正常，黄=未登录，红=shim 没跑），
  点开是账号池（点一下切换）、今日签到、`429 自动换号` / `每日自动签到` 开关、一键重启服务。
* **面板**：账号池（勾选成员 / 排序 / 批量签到 / 批量测试）、模型表（上下文 / 积分倍率 / 图片开关）、
  成长中心、设备身份与 SDK 设置。
* **命令面板**：`WorkBuddy: 今日签到`、`WorkBuddy: 重启服务`。
* **设置 ▸ 插件 ▸ WorkBuddy**：与面板同一张卡片。

数据走插件自己的后端命名空间 `/api/plugins/hermes-workbuddy-connect/`（`dashboard/plugin_api.py`），
渲染进程不直接连回环 shim——既避开 CORS，也不把任何凭证放进前端。

> 桌面插件的扫描是**打开「设置 ▸ 插件 ▸ 管理插件」时才触发**的，不是启动时。
> 首次装好后进那个页面一次，把 WorkBuddy 的开关打开即可；后端路由仍需重启 App 才挂载。
> 不想用桌面卡片也不影响任何 CLI / 工具功能。

## 提供的工具

| 工具 | 作用 |
|---|---|
| `workbuddy_status` | shim 健康、当前账号、剩余签到积分、429 换号与自动签到开关 |
| `workbuddy_models` | 模型清单：上下文、最大输出、图片/推理、**每次调用的积分倍率** |
| `workbuddy_accounts` | 账号池列表 / 切换账号 / 读取或修改设置 |
| `workbuddy_checkin` | 签到状态与连续天数；`action=checkin` 执行签到 |
| `workbuddy_login` | 发起设备登录，返回验证链接/验证码 |
| `workbuddy_service` | 本地服务 `status / start / stop / restart` |
| `workbuddy_image` | 文生图，返回 `MEDIA:` 路径 |
| `workbuddy_video` | 文生视频 / 图生视频，提交任务后轮询，返回 mp4 |
| `workbuddy_probe` | 可用性测试：真实 25k 输入 token，被限流时读出恢复时间 |

CLI 与工具一一对应：`hermes workbuddy {status,models,accounts,checkin,login,doctor,pool,modelcfg,growth,shim,device,image,video,probe,roster,benefits,transfer,credentials,acl,gateway,diag}`。

## 和 `dsh-connect-workbuddy` 的功能对照

| 能力 | dsh-connect-workbuddy | 本插件 |
|---|---|---|
| 模型接入（国内/国际） | ✅ | ✅（同一 shim，双后端） |
| 逐模型积分倍率 | ✅ | ✅（`workbuddy_models`，随上游 `models_config.json` 刷新） |
| 多账号 / 账号池 | ✅ | ✅（`workbuddy_accounts` / 面板，可切换） |
| 429 自动换号 | ✅ | ✅（shim 内置，`workbuddy_accounts action=settings` 开关） |
| 每日签到 | ✅ | ✅（`workbuddy_checkin`，可配 cron 自动执行） |
| 设备登录 | ✅（插件内流程） | ✅（`workbuddy_login` + 面板内二维码） |
| 逐模型图片开关 | ✅ | ✅（`workbuddy_models action=vision` 或 `hermes workbuddy models --vision kimi-k3-1=off`，写入 provider 的 `overrides.json`） |
| 进程托管 | ❌（宿主应用负责） | ✅ shim 在插件进程内，会话开始自动拉起 |
| 协议面 | OpenAI（宿主） | OpenAI + Anthropic + Responses |
| 依赖 DSH / 桌面应用 | 需要 | 不需要，凭据自己管理 |
| 退出/清理 | ✅ | ✅ `hermes workbuddy stop`（只停自己起的服务） |

## 配置（环境变量，均可选）

| 变量 | 默认 | 说明 |
|---|---|---|
| `WORKBUDDY_SHIM_PORT` | `8791` | 进程内 shim 端口（provider 侧同名变量控制它连哪个端口） |
| `WORKBUDDY_BASE_URL` | `http://127.0.0.1:8791/v1` | 直接指定 provider 的上游地址 |
| `WORKBUDDY_STATE_DIR` | 无（回落 `~/.workbuddy2api`） | **状态根目录**：池、设置、事件、设备盐、签到记录都在这里 |
| `WORKBUDDY_ACCOUNTS_DIR` | `$WORKBUDDY_STATE_DIR/accounts`，未设状态目录时 `~/.workbuddy2api/accounts` | 账号库（只读路径） |
| `WORKBUDDY_HOME` | `$HERMES_HOME/workbuddy` | `data_dir()` 的第二选择；设了 `WORKBUDDY_STATE_DIR` 就被它盖过 |
| `WORKBUDDY_DEVICE_TOKEN_FILE` | 空（不读文件） | 设备身份真 token 的显式文件；不设就走桌面 App 的 SDK |
| `WORKBUDDY_DEVICE_SDK_ENABLED` | 开 | 只有显式 `0/false/no` 才关掉 SDK 档 |
| `WORKBUDDY_TURING_SDK_DIR` | 自动探测 | 指定 WorkBuddy 桌面 App 的 `native/turing-sdk` 目录 |

状态目录里会出现这些文件：`shim-token`（本机随机密钥）、`shim-settings.json`、
`shim-events.jsonl`（请求统计，4000 行 / 512 KB 触发裁剪）、`pool-cn.json` /
`pool-global.json`、`pool-hidden-{cn,global}.json`、`plugin-settings.json`、
`daily-done.json` / `daily-done.global.json`、`.workbuddy-device.json`（设备盐）。

## 每日自动签到

签到开关在面板与 `shim-settings.json` 里（`auto_checkin_enabled`）：

```bash
hermes workbuddy accounts            # 查看当前设置
hermes workbuddy pool checkin        # 批量签到（已签的跳过）
```

也可以交给 Hermes 的 cron，把结果发到任意渠道：

```
每天 09:10 执行：调用 workbuddy_checkin（action=checkin），把结果告诉我
```

## 隐私与安全

* shim 只监听 `127.0.0.1`，且要求 `Authorization: Bearer <token>`，不对外暴露。
* 凭据由 `credentials.py` 自己保管在账号库里，**不复制、不上传**；导出文件含活 token，已在 `.gitignore` 里禁止提交。
* 本插件不含遥测；所有网络请求只发生在你机器与 WorkBuddy 上游之间。

## 已知边界

* 不需要 `uv`，也没有外部进程：shim 跑在插件自己的进程里。
* 上游偶发 502（`SSL: UNEXPECTED_EOF_WHILE_READING`）时，`shim` 会把失败原因写进 `errors.log`。
* Windows 上 shim 无窗口运行，日志在 `$HERMES_HOME/workbuddy/shim.jsonl`。

## 许可

MIT。第三方组件见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

## 积分口径（重要）

面板和状态栏里的数字**不是**签到活动的那本账：

| 显示 | 来源 | 说明 |
|---|---|---|
| 剩余积分 / 全部账号合计 | `POST https://www.codebuddy.cn/v2/billing/meter/get-user-resource`（桌面端同款账单接口） | 按账号汇总所有未过期额度包，`live_remaining` 即 WorkBuddy 客户端显示的数 |
| 签到积分 | 签到接口的 `total_credits` | 「Buddy加油站」赛季活动账本，签到 +100 加在这里，不抵扣调用 |
| 即将过期 | 同上账单接口，`ExpiredTime` 落在 3 天内 | 只统计还没过期的包，过期包不计入余额 |

凭证只在本机读取（`~/.workbuddy2api/accounts/account-*.json` 的 `auth.accessToken`），只用于这一次账单请求，不落盘、不写日志、不进渲染进程。

## 账号池

面板（状态栏胶囊或右侧 WorkBuddy 面板）与「设置 ▸ 插件 ▸ WorkBuddy」都有账号池：

* **+ 添加账号** —— 选国内版/国际版 → 开始登录 → 弹出授权链接（可打开/复制）→ 在浏览器里登录 → 插件每 2 秒轮询，账号落地后自动收起并刷新列表。
* **切换** —— 点账号行即切换为该账号（`POST /accounts/activate`）。
* **移除** —— 行尾 `×`，点两次确认（第一次变成 `!`）。
* **限流冷却时长** —— 30/60/120/300 秒，写进 `shim-settings.json` 的 `default_cooldown_seconds`。
* **⏳ 标记** —— 该账号当前有模型处于限流冷却（悬停看模型名）。


## 账号池（v0.6.0）

一个账号「登录了」不等于「要拿它花积分」。所以成员是勾选出来的：

| 能力 | 行为 |
|---|---|
| 成员勾选 | 只有勾选的账号参与轮换；状态在 `~/.workbuddy2api/pool.json` |
| 排序四档 | 可用优先 / 快过期先花 / 积分高优先 / 新登录优先 |
| 批量签到 | **先查当天状态，已签的不发写请求**；单个失败不中断整批 |
| 批量测试 | 会真实消耗积分，所以只在点了确认之后跑 |
| 隐藏而非删除 | 只写 `pool-hidden.json`，凭据文件不动，桌面 App 的登录完全不受影响 |
| 企业版识别 | `account.enterpriseId` 非空 → 签到/福利全部禁用（上游对这类成员一律 10001，读接口却照样列出来标「未领」） |

```bash
hermes workbuddy pool                     # 账号池全貌
hermes workbuddy pool members --ids acct_1,acct_2
hermes workbuddy pool order --order expiring
hermes workbuddy pool checkin             # 批量签到（已签的跳过）
hermes workbuddy pool hide --ids acct_3   # 只隐藏，不删凭据
hermes workbuddy pool suggest             # 当前账号不行了，该切到哪个（只给建议，不动手）
```

## 逐模型设置（v0.6.0）

```bash
hermes workbuddy modelcfg show
hermes workbuddy modelcfg set --model glm-5.2 --set context_window=100000
hermes workbuddy modelcfg set --model kimi-k3-1 --set default_reasoning=high --set vision=false
hermes workbuddy modelcfg reset
```

三条硬规则：

1. **图片输入分「已核验 / 未核验」**——上游的 `supportsImages` 是平台侧声明，不等于模型真能看图；没资料的 id 一律按未核验，不猜。
2. **默认推理档取模型自己的中档**，不是最弱档——默认把思考调低是省小钱办大事的反面。
3. **off 档对 9 个模型恒为禁止且不可改**——上游对它们回 400/11133，而且一旦被当默认档位，会让该模型每次 `/compact` 都连带失败。

## 成长中心（v0.7.0）

连签奖励与「今日活跃」热力墙，两项都是**每账号每天一次**的事实，不是可以重试的任务。
所以这里只做两件事：把状态读准，把写操作交到你手上。

```bash
hermes workbuddy growth status --upstream   # 只读：连签天数、今日是否活跃、哪档可兑
hermes workbuddy growth redeem              # 兑换所有 available 的档位
hermes workbuddy growth activity            # 点亮今日活跃（已活跃的账号一条会话都不发）
```

### 三条路径前缀互相矛盾，别「统一」

| 域 | 路径 | 说明 |
|---|---|---|
| 签到 / 计费 | `/v2/billing/meter/*` | **必须**带 `/v2` |
| 连签 / 兑换 | `/activity/growth/streak`、`/activity/growth/redeem` | **不能**带 `/v2`，带上就是 404 |
| 热力墙 | `/v2/activity/growth/heatmap` | 这一条**偏偏要**带 `/v2` |

三条都是实测出来的，`growth.py` 里每个常量各自带注释钉住。

### 兑换只碰 `available`

上游的状态词表是 `locked`（连签不够）/ `claimed`（本轮已兑）/ `available`（现在能兑）。
我们只兑 `available`，其余一律不动——兑一个 `locked` 是白挨一次拒绝，重复运行必须是空操作。

示意（数值为编造，形状取自实际输出）：

```
账号A  ｜连签 2 天 ｜7d claimed, 14d claimed, 28d locked
账号B  ｜连签 1 天 ｜三档全 locked
账号C  ｜连签 21 天｜7d claimed, 14d claimed, 28d locked（还差 7 天）
```

### 「今日活跃」只认控制台 ACP 通道

普通 `/v2/chat/completions` 照常计费，但热力墙不动（实测 `is_active` 仍是 `false`）。
上游只把**控制台 ACP 会话**里的一轮对话算作真实对话，四步：

1. `POST /console/as/conversations/` → `data.{id, session:{link, token, sessionId}}`
2. `GET  /console/as/conversations/{id}/session`（首包没带 link/token 时）
3. `GET  {session.link}`（`Accept: text/event-stream`）→ 响应头 `acp-connection-id`
4. `POST {session.link}` JSON-RPC 2.0：先 `initialize`，再 `session/prompt`

`activate()` 的规矩：

- **先读热力墙**。今天已经活跃就一条会话都不发（三个账号现在都是这个状态）。
- 发出去之后轮询 4×1.5s 确认。**确认不到就报 failed**，不会因为「请求成功」就说点亮了。
- 模型 id 取**该账号所在区**目录里的第一个具体模型，跳过 `auto` 这类路由别名——硬编码
  `deepseek-r1` 在两个区里都不存在。

### 为什么默认不自动跑

「点亮今日活跃」每账号每天要真发一条对话，花的是积分。所以：

- 自动开关**默认关**，要开是显式的；
- 手动按钮/命令点了才跑；
- 当天已完成落盘（`~/.workbuddy2api/daily-done.json`），重跑不再发请求；
- 批量逐行隔离，一个账号失败不影响其它行。

## 自建 chat 通道（v0.5.0）

模型请求走我们自己的 loopback shim（`shim.py`，`127.0.0.1:8791`），不再有任何外部转发进程。
**请求路径**必须归我们，否则下面这些功能没有地方落地：

| 能力 | 做什么 | 开关 |
|---|---|---|
| 渠道校验改词 | 上游 `11128` 会把「我是某家的模型」当成别的客户端自我介绍；按**句式**（而非词表）摘掉这类整行，正文里的厂商名不动 | `channel_rewrite`（默认开） |
| `off` 档位拦截 | 9 个模型对 `reasoning_effort: "off"` 直接 400 / `11133`，且会连带 `/compact`；命中就从请求里摘掉这个字段 | 常开 |
| 排队码措辞 | `6020/6021/6022` 翻译成「你排在第 N 位 / 队列已满 / 已达上限」，并明确建议换模型 | 常开 |
| 真实输入置底 | 宿主追加的 reminder 块移到用户原话之前，让用量页「请求」列显示的是你真正说的话 | `keep_prompt_last` |
| 标题请求分流 | 识别宿主的标题模板，转给便宜模型 | `session_title` |
| 用量身份 | 请求头声明 `X-IDE-Name/Type` | `usage_identity` |

```bash
hermes workbuddy shim stats        # 近 7 天：请求数、11128 次数、改词命中、结论
hermes workbuddy shim stats --days 30 --json
hermes workbuddy shim status                      # 端口、base_url、开关
hermes workbuddy shim settings --set channel_rewrite=false
hermes workbuddy shim start | stop
```

### 设备身份（v0.5.1）

| 档位 | 出站头 | 来源 |
|---|---|---|
| 真实档 | `X-Device-Token` | 官方客户端刷新的 token 文件（`device.token_file` 或 `WORKBUDDY_DEVICE_TOKEN_FILE`） |
| 虚拟档 | `X-Machine-ID` + `X-Session-ID` | `sha256(命名空间\0盐\0用途\0uid)` 前 36 位，盐在本机生成 |
| 不发 | — | 盐不可读 / 无 uid / `device.enabled=false` |

两档**互斥**：真 token 在场时不叠加派生 id（同时出现等于自证不一致）。
盐只在文件不存在时生成；文件存在但读不懂一律判 `unreadable` 并停止发头——
换盐等于换设备，那正是风控最想抓的信号。

```bash
hermes workbuddy device          # 当前档位、出站头、盐与 token 状态
```

安全：只绑 `127.0.0.1`，且要求 `Authorization: Bearer <token>`
——本机其他进程猜到端口也花不掉你的积分。token 在 provider 侧**每次调用时读取**，
轮换不需要重启。

### 为什么不自动「继续」（11128 之后）

续写是在症状上打补丁，改词是在病因上。所以先量：`shim stats` 记下每次请求的
模型、错误码、摘了几行，并直接给出结论——11128 为 0 就说明改词已经挡住，不需要
续写；占比高说明**句式漏了**，该改的是匹配规则。

```bash
hermes workbuddy shim stats
# 近 7 天：128 次请求，2 次失败
# 11128（渠道校验）：0 次
# 结论：改词已经挡住了：不需要自动继续
```

provider 的 `base_url` 指向 shim；shim 在会话开始时自动拉起（`enabled: false` 可关）。

## 工具（agent 可直接调用）

| 工具 | 作用 |
|---|---|
| `workbuddy_status` / `workbuddy_accounts` / `workbuddy_checkin` / `workbuddy_login` / `workbuddy_service` | 服务健康、账号池、签到、设备登录、启停 |
| `workbuddy_models` | 模型目录 + 逐模型图片开关 |
| `workbuddy_image` | 文生图（国内区 `hunyuan-image-alpha`，实测单张 6.57 积分），返回 `MEDIA:` 路径 |
| `workbuddy_video` | 文生视频/图生视频（`kling-video-v3`、`minimax-video-h3`），提交任务后轮询，返回 mp4 |
| `workbuddy_probe` | 可用性测试：真实 25k 输入 token，被限流时读出恢复时间 |

CLI：`hermes workbuddy {status,models,accounts,checkin,login,doctor,pool,modelcfg,growth,shim,device,image,video,probe,roster,benefits,transfer,credentials,acl,gateway,diag}`。

## app 通道 vs CLI 通道（为什么面板有活动标签）

`/v3/config` 按 **User-Agent 声称的渠道**返回不同的产品配置：CLI UA 只回 35 个模型且没有 `modelPromotions`；`WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0` 回 **58 个模型 + 5 条活动 + 1 个订阅档**。所以活动标签、订阅档、真实倍率都来自 `upstream.py` 的 app 通道读取。

详见 [docs/DSH-PARITY.md](docs/DSH-PARITY.md)。
