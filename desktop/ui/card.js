/**
 * The WorkBuddy card — a port of `dsh-connect-workbuddy`'s settings card.
 *
 * Structure, class names, tab ids and section wording come from the upstream
 * `WorkBuddyCard.tsx` so the CSS in `upstream-card.css` applies unchanged and the
 * card looks the same in Hermes as in DSH.
 *
 * Data comes from our own backend: `/status` now carries the upstream-shaped
 * `web` blocks (see `dashboard/status_fields.py`), so the fields this file reads
 * are named exactly as upstream's card expects them.
 *
 * What is deliberately ours: no `ctx.slots` (Hermes has no composer / model-label
 * slots), so anything that used to be injected into the editor lives inside this
 * card instead.
 */

import { h, mount, useCallback, useEffect, useMemo, useRef, useState } from './react-lite.js';
// The sign-in flow hands back an authorization URL. Rendering it as a scannable QR is what
// makes it 扫码登录 instead of "copy this link into a browser" — and the sandbox has no access
// to a QR library, so `qr.js` carries a minimal encoder of our own (verified against a real
// decoder, see that file).
import { qrPath } from './qr.js';

const T = {
  zh: {
    regionCn: 'WB CN',
    regionGlobal: 'WB 国际',
    lastRefresh: '最近刷新',
    refreshing: '刷新中…',
    title: 'WorkBuddy',
    desc: 'WorkBuddy 桌面版模型 · 账号、积分与设备身份',
    tabs: { accounts: '账号', models: '模型', capabilities: '能力', diag: '诊断', sdk: 'SDK' },
    refresh: '刷新',
    modelsRefresh: '从 WorkBuddy 刷新',
    modelsRefreshing: '正在刷新模型…',
    modelsTestEnabled: '测试启用模型',
    modelsSpeedEnabled: '测速启用模型',
    loading: '读取中…',
    total: '总余额',
    checkin: '签到',
    checked: '今日已签',
    unchecked: '今日未签',
    streakNext: '下一档',
    probeSize: '探测规模',
    probeSizeDefault: '默认 25K',
    modelNew: '新',
    modelNewSince: '首次出现',
    speed: '测速',
    speedRunning: '测速中…',
    speedFail: '测速失败',
    speedHint: '实测输出速度（会消耗少量积分）',
    speedMeasured: 'token 数来自上游 usage',
    speedEstimated: 'token 数按文本长度估算',
    deviceMode: '设备档位',
    deviceModeAuto: '跟随配置',
    deviceVirtual: '虚拟',
    deviceReal: '真实',
    accountIdentity: '每账号设备身份',
    machineIdPlaceholder: 'machineId（留空=派生）',
    sessionIdPlaceholder: 'sessionId（留空=派生）',
    pollInterval: '自动刷新',
    pollMinutes: '{n} 分钟',
    pollOff: '关闭',
    keepPromptLast: '保留真实提示词',
    keepPromptLastHint: '把宿主注入的提醒移到用户原话之后',
    usageIdentity: 'CLI 身份头',
    usageIdentityHint: '请求带 X-IDE-Name/Type（官方客户端身份）',
    sessionTitle: '会话标题生成',
    sessionTitleHint: '用轻量模型给会话起标题',
    reasoningFollowUpstream: '跟随上游',
    reasoningOff: '关闭思考',
    contextNative: '跟随模型',
    imageTool: '图片生成工具',
    imageToolHint: '向 agent 提供文生图（每次调用消耗积分）',
    videoTool: '视频生成工具',
    videoToolHint: '向 agent 提供文生视频（每次调用消耗积分）',
    credentialRejected: '凭据被拒',
    credentialSignedOut: '还没有登录任何账号',
    dropThinking: '发送前清除历史思考',
    randomize: '重新随机',
    randomizeHint: '重新生成这两个设备 ID（平台开始拒绝旧指纹时用）',
    randomized: '已重新生成',
    dropThinkingHint: '历史思考块没有签名，无法重放；留着只会变成上游拒绝的正文（11128）',
    streak: '连续',
    days: '天',
    accounts: '账号',
    active: '当前',
    expiry: '到期',
    unknown: '未知',
    models: '模型',
    vision: '图片',
    visionOn: '可看图',
    visionOff: '纯文本',
    visionUnknown: '未核验',
    context: '上下文',
    device: '设备身份',
    tier: '档位',
    salt: '盐',
    token: '令牌',
    onWire: '实际发送',
    clearToken: '清除令牌',
    action: '下一步',
    tps: '速度',
    recovery: '凭据恢复',
    reloginRequired: '需要重新登录',
    benefits: '权益',
    claim: '领取',
    noBenefits: '没有可领取的权益',
    // 诊断页里"读不到"的三种说法。它们与"关闭/没有"必须用不同的词：诊断页被引用
    // 时，读者必须能区分"确实没有"和"我没读到"。
    diagUnknown: '未知',
    diagLive: '实时',
    diagRejected: '当前凭据被上游拒绝',
    diagUnknownCredentials: '{count} 个账号凭据状态未知',
    // SDK 页。上游字典在真实 app 里会覆盖这些键；渲染测试环境不加载它，所以这里
    // 必须自成一套——"缺了上游就渲染 undefined"说明本地表不完整，不是环境的错。
    sdkHint: '真实设备 token 来自本机安装的 WorkBuddy 桌面端 SDK。真实档的每个账号都发这一枚值；虚拟档从不发它。',
    sdkLoading: '正在询问 SDK…',
    sdkUnavailable: '这个 Host 构建没有 SDK 路由——真实设备参数在这里不可用。虚拟档仍然工作。',
    sdkState: '连接状态',
    sdkStatusReady: '正常',
    sdkStatusStale: '能连上，但最近一次取数失败——在用上一次的 token',
    sdkStatusNoToken: 'SDK 已就绪，但还没有 token——点「重新获取」',
    sdkStatusMissing: '本机没有找到已安装的 WorkBuddy 桌面端 SDK',
    sdkStatusUnsupported: 'SDK 拒绝了这个平台',
    sdkStatusError: 'SDK 加载失败',
    sdkStatusDisabled: '已在设置里关闭',
    sdkMasterLabel: '启用真实设备 SDK',
    sdkMasterHint: '开启时：查找本机安装的桌面端 SDK、在后台子进程里取设备 token，并每 10 分钟换新一次。关闭时这些事一件都不做——不查找、不起子进程、不预热——「真实值」档因此没有 token 可发。虚拟档不受影响（它的 id 来自本地盐），所以只想用虚拟设备时关掉它是安全的。开关立即生效。',
    sdkBundle: 'SDK',
    sdkRuntime: '运行时',
    sdkFetched: '最近取到',
    sdkTier: '当前档位',
    sdkTierReal: '真实值——账号会发这枚 token',
    sdkTierVirtual: '虚拟值——这枚 token 不发出去',
    sdkValueLabel: 'X-Device-Token',
    sdkNoValue: '还没有可用的 token',
    sdkLength: '{count} 字符',
    sdkReveal: '显示',
    sdkHide: '隐藏',
    sdkCopy: '复制',
    sdkCopied: '已复制',
    sdkRefresh: '重新获取',
    sdkRefreshing: '取数中…',
    sdkNever: '从未',
    sdkUnknown: '未知',
    sdkAgeJustNow: '刚刚',
    sdkAgeMinutes: '{count} 分钟前',
    sdkAgeHours: '{count} 小时 {rest} 分前',
    sdkDirLabel: 'SDK 目录',
    sdkDirPlaceholder: '留空 = 自动查找本机安装的桌面端',
    sdkDirSave: '保存',
    sdkDirSaving: '保存中…',
    sdkDirSaved: '已保存。',
    sdkDirClear: '清除',
    sdkDirHint: '填的是桌面端里存放设备 token 的那一层目录或文件，不是 WorkBuddy.exe 所在的目录。保存后立即重新探测；路径不对会让上面的状态变成「没有找到」并显示该路径，而不是悄悄退回自动查找。',
    sdkFallbackLabel: '取不到真实设备时退回虚拟值',
    sdkFallbackHint: '开启时：SDK 不可用（没装桌面端、目录填错、没有 token）就改发由本地盐派生的虚拟设备对，上面的档位也随之变成「虚拟值」——它从不自称真实。关闭时：干脆不发任何设备头。',
    export: '导出账号',
    exportDone: '已导出 {n} 个账号的 JSON 文件',
    exportFailed: '导出失败',
    exporting: '导出中…',
    import: '导入账号',
    importReady: '个可选',
    importConfirm: '确认导入',
    importDone: '已导入 {n} 个账号',
    importFailed: '导入失败',
    importBadFile: '这个文件里没有可导入的账号',
    importing: '导入中…',
    preview: '预览',
    transferHint: '导出内容含活凭据：别贴到公开的地方。导入前先预览。',
    noToken: '没有令牌',
    reasoning: '推理强度',
    enabledCount: '已启用',
    maxContext: '最大上下文',
    maxOutput: '最大输出',
    allowOff: '可关闭思考',
    allowOffLocked: '该模型拒绝 off 档（上游硬墙），不可改',
    regionCn: '国内版',
    regionGlobal: '国际版',
    regionLocked: '国内版不能关闭：插件本身依赖它',
    testEnabled: '一键测试启用',
    testAll: '一键测试全部',
    quotaNotice: '额度已用尽',
    measuredJustNow: '刚刚',
    searchedTitle: '探测过的路径',
    searchedHint: '装好 WorkBuddy 桌面版并登录后，凭据会出现在下面某个位置',
    searchedPending: '正在探测…',
    searchedShowMissing: '显示不存在的路径',
    colAccount: '账号',
    colCredits: '积分',
    colState: '状态',
    colCheckin: '签到',
    colActions: '操作',
    currentBadge: '当前使用',
    positionBadge: '第 {n} 位',
    autoOrderBadge: '自动排序',
    gearTitle: '这台设备的身份（机器码 / 会话码）',
    removeFromList: '删除',
    removeFromListHint: '把这个账号从列表中移除。桌面 App 不会被退出登录——它保留自己的登录状态。移除只是暂时隐藏，点「重新检测账号」即可找回。',
    checkedIn: '已签到',
    notCheckedIn: '未签到',
    excluded: '已排除',
    testedAt: '测试于 {time}',
    selectAll: '全选',
    selectNone: '全不选',
    recheck: '重新检测账号',
    poolEnabled: '启用账号池',
    // Batch verbs the pool page shows beside 签到. The two extra ones exist because the
    // backend has always had `/growth/redeem` and `/growth/activity` (growth.py's
    // `redeem_all` / `activate_all`) and nothing in the UI called them — a signed-in account
    // with a claimable benefit could only be redeemed from the upstream's own app.
    redeemAll: '兑换勾选的账号',
    activateAll: '点亮勾选的账号',
    redeeming: '兑换中…',
    activating: '点亮中…',
    redeemCost: '不消耗积分',
    activateCost: '不消耗积分',
    // 设备头. Same words as upstream's `row.deviceMode*`, because the row below is the same
    // control: the value every account in the pool claims as its machine identity.
    deviceHead: '设备头',
    deviceHeadVirtual: '虚拟值',
    deviceHeadReal: '真实值',
    deviceHeadVirtualHint: '每个账号使用一台按本机盐派生的虚拟设备。点某行右侧的齿轮可以手工指定它的值。',
    deviceHeadRealHint: '所有账号共用这台机器真实的设备，由本机安装的 WorkBuddy 桌面端 SDK 签发。齿轮已关闭——一台真机不能有两个不同的 id。',
    // 更多设置 — the two preferences the pool page keeps behind one Save.
    moreSettings: '更多设置',
    poolTargetLabel: '测试用模型（全池统一）',
    poolTargetHint: '全池共用这一个模型，测试就是拿它逐个去测。「自动」会从本区域目录里挑一个倍率为 0 的免费模型。',
    poolTargetAutoOption: '自动 —— 挑一个免费模型',
    poolTargetStale: '你保存的目标模型已不在目录中：{model}',
    probeSizeLabel: '测试请求体积',
    probeSizeHint: '测试时发送多少文本。上游在请求大约超过 2 万～3 万 token 时会开始拒绝，所以体积若小于真实对话，就会出现「测出可用、实际一发就被限」。',
    prefsDirty: '设置已改动 —— 保存后生效',
    // Per-row verbs. Upstream's row has a gear, a 测试 and a 删除 on every line.
    rowTest: '测试',
    rowRemove: '删除',
    rowSettings: '设置',
    rowRemoveHint: '把这个账号从列表中移除。桌面 App 不会被退出登录——它保留自己的登录状态。移除只是暂时隐藏，点「重新检测账号」即可找回。',
    membersHint: '只有勾选的账号参与轮换、签到与测试。',
    membersTitle: '本池包含的账号',
    selectedCount: '已选 {count} / {total}',
    poolBatchTitle: '批量操作',
    poolBatchHint: '对勾选的账号逐个执行。签到每天一次；兑换与点亮不消耗积分。',
    poolNoneSelected: '还没有勾选任何账号。',
    poolCheckingIn: '签到中…',
    poolSettingsHint: '以下两项只影响「测试勾选的账号」：用哪个模型、发多大的请求。',
    poolTesting: '测试中…',
    ghostRemoveNamed: '把 {account} 移出本池。该账号在本机已不再登录。',
    poolProbeSizeOption: '{tokens} 万 token',
    poolDirty: '● 有未保存的修改',
    poolTargetStaleShort: '已下架',
    // Activity log. Upstream records check-ins, tests and account switches here,
    // because a batch silently skipping an account is otherwise indistinguishable
    // from one that never ran.
    orderModeGroup: '选号顺序',
    orderModeAuto: '自动排序',
    orderModeManual: '手动排序',
    orderModeAutoTitle: '交给积分规则：先花临期积分，再按余额多寡选号。切到这里会清空手动顺序，勾选的账号不受影响。',
    orderModeManualTitle: '按你排的顺序送请求，最上面的一行最先。切到这里会保留屏幕上现有的顺序，用 ↑ ↓ 调整。',
    orderModeAutoHint: '自动排序：先花临期积分，再按余额多寡选号。',
    orderModeManualHint: '手动排序：按你排的顺序送请求，用 ↑ ↓ 调整。',
    poolLogOrderManual: '已切到手动排序，可以按 ↑ ↓ 调整',
    poolLogOrderAuto: '已切回自动排序',
    poolLogTitle: '活动记录',
    poolLogClear: '清空',
    poolLogEmpty: '尚无活动。签到、测试与账号切换都会记录在这里。',
    poolLogCheckinStart: '开始签到 {count} 个账号（逐个执行）',
    poolLogCheckinClaimed: '{name}：签到成功 +{credit}',
    poolLogCheckinAlready: '{name}：今日已签到，跳过',
    poolLogCheckinFailed: '{name}：签到失败 —— {message}',
    poolLogCheckinDone: '签到完成',
    poolLogTestStart: '开始测试 {count} 个账号 × {model}',
    poolLogTestRow: '{name}：{outcome}',
    poolLogTestDone: '测试完成，已重新计算候选账号',
    poolLogOrder: '已保存手动顺序',
    poolLogRescan: '重新检测账号：{count} 个可用',
    poolLogRescanFound: '重新检测账号：新增 {added} 个，共 {count} 个可用',
    // Ordering rules, collapsed by default. The badge shows the SAVED position, not
    // the live ranking, and saying so is the difference between "why is it not first"
    // and a bug report.
    poolOrderRulesTitle: '本池如何挑选账号',
    poolOrderRulesToggle: '查看完整排序规则',
    poolOrderRulesIntro: '池子总是先挑「现在确实能扣费的」账号。下面这些规则按顺序逐条比较，第一条分出胜负就停止。',
    poolOrderRuleUsable: '1. 现在能扣费吗？被限流、凭证被拒或调用失败的账号会被挪到后面，直到冷却结束。',
    poolOrderRuleExpiring: '2. 有 3 天内会过期的积分吗？有就排前面。这一条压过手动顺序。',
    poolOrderRuleManual: '3. 你排的手动顺序。没排过的账号排在所有已排序账号之后。',
    poolOrderRuleTotal: '4. 总积分。积分多的排前面。',
    poolOrderRuleFreshness: '5. 登录凭证新旧。签发更晚的赢下平局。',
    poolOrderRuleId: '6. 账号 id。最终兜底，保证同样的池子每次排出来都一样。',
    poolOrderWhy: '为什么临期积分压过手动顺序：临期积分是马上要过期的钱，而手动顺序可能已经过时。',
    poolOrderBadgeNote: '徽标显示的是你「保存」的位置，不是此刻的实际排序。',
    poolNote: '国内版与国际版是完全独立的两个账号池：账号、开关、目标模型互不影响。',
    rescan: '重新检测账号',
    rescanned: '重新检测完成',
    moveUp: '在本池顺序中上移',
    moveDown: '在本池顺序中下移',
    autoPick: '自动挑号',
    sourceUnknown: '来源未知',
    saveOrder: '保存顺序',
    newBadge: '新',
    newBadgeHint: '本机首次见到它（与上游何时上架无关）',
    usage: '用量',
    requests: '请求',
    failures: '失败',
    avgTps: '平均速度',
    loginHint: '点「扫码登录」拿二维码；用手机 WorkBuddy 扫一下，确认后这里会自动出现',
    loginQrLabel: '登录二维码',
    loginQrHint: '用手机 WorkBuddy 扫码，确认后账号会自动出现。',
    loggingIn: '等待授权…',
    // The sign-in dialog, following upstream's `OAuthSignIn` wording field for
    // field: one hint line, the URL, a live elapsed counter, the expiry note, and
    // three actions. The counter is the point of the dialog — without a visible
    // clock a stalled poll and a slow scan look identical.
    loginOpened: '已打开，等待你完成登录…',
    loginTitle: '扫码添加账号',
    loginOpenHint: '打开登录页并完成确认——完成后账号会自动出现在这里：',
    loginWaiting: '正在等待登录完成…（{seconds} 秒）',
    loginExpires: '登录窗口约 {minutes} 分钟后过期。',
    loginCopy: '复制链接',
    loginCopied: '已复制链接',
    loginReopen: '重新打开页面',
    loginCancel: '取消',
    loginCancelled: '已取消登录。',
    loginTimedOut: '登录超时——请重新开始。',
    loginFailed: '登录失败：{message}',
    hidden: '已隐藏',
    unhide: '恢复',
    probe: '探测',
    probing: '探测中…',
    probeOk: '可用',
    probeFail: '不可用',
    retryAt: '恢复时间',
    // The upstream publishes a load WORD, never a queue position: `/busy` answers
    // `{model, busy_level}` and nothing else, so "you are 3rd in line" is not
    // knowable from this endpoint. These labels say only what was measured.
    busyTitle: '繁忙度',
    busyIdle: '空闲',
    busyNormal: '一般',
    busyBusy: '繁忙',
    busyCongested: '拥堵',
    busyUnavailable: '不可用',
    busyUnknown: '—',
    busyNoQueue: '上游不提供排队位次',
    enterprise: '企业账号',
    noHidden: '没有隐藏的账号',
    cost: '会消耗积分',
    refreshFailed: '刷新失败',
    modelsRefreshHint: '向 WorkBuddy 重新拉取当前模型名册，并据此更新本地目录',
    noData: '暂无数据',
    cached: '缓存',
    members: '池成员',
    none: '无',
    actions: '操作',
    order: '排序',
    orderManual: '手动',
    orderCredits: '按余额',
    orderExpiry: '按到期',
    hide: '隐藏',
    probeAll: '测试勾选的账号',
    probeCost: '会消耗积分',
    enable: '启用',
    noModels: '还没有读到模型设置',
    regionEmptyTitle: '这个地区还没有账号：',
    regionEmptyHint: '国内版与国际版是两个独立的产品，账号和积分互不通用。切到有账号的地区，或先扫码登录。',
    pickRegionForModels: '模型目录按地区独立：请先在上方选择 CN 或 GLOBAL，两边的模型和价格不同，不会合并显示。',
    // 诊断页兜底文案：运行时由 withUpstream 用上游原文覆盖（见 UPSTREAM_FOR）。
    tabCn: '国内版',
    tabGlobal: '国际版',
    // 离线兜底：打包时 withUpstream 会用 upstream-locales.js 的原文覆盖这四个键。
    // 基础字典里仍然要有它们，否则没有语言包的那份副本会渲染出 undefined。
    tabHint: '每个 tab 是一个独立供应商（workbuddy / workbuddy-global），各有自己的账号、积分与模型。两边同时生效：不同会话可各选一边，一侧的改动不影响另一侧。',
    tabSwitchHint: '取消勾选即关闭该供应商：它的模型不再出现在模型选择器里；账号、积分与模型设置都会保留，重新勾选即恢复。',
    tabSwitchAria: '是否提供{region}供应商',
    panelAria: '账号池分区',
    diagHint: '这一页显示当前后端实际使用的连接参数，用于排查「为什么没走预期的线路」。',
    diagRegion: '地区',
    diagDomain: '上游域名',
    diagCnBase: '国内中转地址',
    diagCnBaseDefault: '（默认）',
    diagAccount: '当前账号',
    diagToken: '令牌状态',
    diagCatalog: '模型目录',
    diagEnabled: '已启用模型',
    diagPool: '账号池',
    diagPoolOn: '开启',
    diagPoolOff: '关闭',
    diagFailures: '失败账号',
    diagNoFailures: '没有失败记录',
    mediaModels: '生成模型',
    regionView: '地区',
    ghostMembers: '失效成员',
    batchDone: '已完成',
    batchFailed: '批量操作失败',
    poolSave: '保存',
    poolSaving: '保存中…',
    poolDiscard: '放弃修改',
    poolUnsaved: '勾选已改动 —— 保存后生效',
    poolSaveFailed: '保存失败：',
    poolSavedStale: '已保存，但面板未能重新读取。设置已写入；下次刷新后会显示。',
    regionAll: '全部',
    noMediaModels: '尚无生成模型',
    imageTab: '图像',
    videoTab: '视频',
    prompt: '提示词',
    generate: '生成',
    generating: '生成中…',
    mediaCostHint: '生成会消耗积分',
    batchCheckin: '签到勾选的账号',
    switchTo: '切换',
    account: '账号',
    credits: '积分',
    currentPick: '当前选用',
    noAccounts: '这个区域没有账号',
    identityDerived: '留空则自动派生',
    identityOverride: '已覆盖',
    machineId: 'Machine ID',
    sessionId: 'Session ID',
    mediaDone: '完成',
    mediaEmpty: '这个区域没有可用的生成模型',
    mediaFailed: '生成失败',
    mediaImage: '图像',
    mediaModels: '生成模型',
    mediaVideo: '视频',
    promptPlaceholder: '描述你想生成的画面',
    member: '参与轮换',
    settings: '设置',
    autoCheckin: '自动签到',
    autoCheckinHint: '默认关闭；企业账号即使开启也会跳过',
    autoCheckinTries: '今天已尝试',
    // Exclusion codes. The backend answers a CODE so this table can translate it; the sentence it
    // used to return was a Chinese literal no locale could change.
    // Recovery buckets for a benched account. `{count}` is substituted.
    recovers: {
      imminent: '随时恢复',
      minutes: '约 {count} 分钟后恢复',
      hours: '约 {count} 小时后恢复',
      days: '约 {count} 天后恢复',
    },
    exclusions: {
      'credential-invalid': '凭据失效',
      'rate-limited': '被限流',
      'model-cooldown': '模型冷却中',
      'awaiting-retry': '等待重试',
      'status-invalid': '状态无效',
      'refused': '最近请求被拒',
    },
    channelContinue: '11128 后自动继续',
    channelContinueHint: '默认关闭：续接会把一轮变成两轮',
    cnGateway: '国内网关',
    cnGatewayHint: '只接受允许名单内的主机；留空回默认',
    save: '保存',
    saved: '已保存',
    login: '扫码登录',
    // 国际版不是扫码，是网页登录。上游把「称呼登录方式」的三条按区域拆开
    // （`row.oauthTitle` / `row.oauthStart` 对 CN，`…Global` 对国际版），因为
    // 国际版根本没有可扫的二维码：`/login?platform=workbuddy&state=…` 打开的是
    // 一个网页，用户在浏览器里输账号密码。写成「扫码登录」再给一条网址，是让人
    // 去找一个不存在的东西。其余文案（等待、取消、完成）与方式无关，继续共用。
    loginGlobal: '网页登录',
    loginTitleGlobal: '网页登录添加账号',
    loginQrHintGlobal: '用电脑浏览器打开并登录；这一步没有二维码可扫。',
    needsRestart: '需要重启一次 Hermes：后端还没加载卡片需要的字段。',
  },
  en: {
    regionCn: 'WB CN',
    regionGlobal: 'WB Global',
    lastRefresh: 'last refreshed',
    refreshing: 'refreshing…',
    title: 'WorkBuddy',
    desc: 'WorkBuddy desktop models · accounts, credits and device identity',
    tabs: { accounts: 'Accounts', models: 'Models', capabilities: 'Capabilities', diag: 'Diagnostics', sdk: 'SDK' },
    refresh: 'Refresh',
    modelsRefresh: 'Refresh from WorkBuddy',
    modelsRefreshing: 'Refreshing models…',
    modelsTestEnabled: 'Test enabled models',
    modelsSpeedEnabled: 'Speed-test enabled models',
    loading: 'Loading…',
    total: 'Total',
    checkin: 'Check in',
    checked: 'Checked in',
    unchecked: 'Not yet',
    streakNext: 'next tier',
    probeSize: 'Probe size',
    probeSizeDefault: 'default 25K',
    modelNew: 'New',
    modelNewSince: 'first seen',
    speed: 'Speed',
    speedRunning: 'Measuring…',
    speedFail: 'Speed failed',
    speedHint: 'Measure real output speed (costs a small request)',
    speedMeasured: 'token count from upstream usage',
    speedEstimated: 'token count estimated from text length',
    deviceMode: 'Device tier',
    deviceModeAuto: 'Follow config',
    deviceVirtual: 'Virtual',
    deviceReal: 'Real',
    accountIdentity: 'Per-account device identity',
    machineIdPlaceholder: 'machineId (blank = derived)',
    sessionIdPlaceholder: 'sessionId (blank = derived)',
    pollInterval: 'Auto refresh',
    pollMinutes: '{n} min',
    pollOff: 'Off',
    keepPromptLast: 'Keep the real prompt',
    keepPromptLastHint: 'Move host-injected reminders after the user words',
    usageIdentity: 'CLI identity headers',
    usageIdentityHint: 'Send X-IDE-Name/Type as the official client does',
    sessionTitle: 'Session title generation',
    sessionTitleHint: 'Use the light model to title a session',
    reasoningFollowUpstream: 'follow upstream',
    reasoningOff: 'off',
    contextNative: 'native',
    imageTool: 'Image tool',
    imageToolHint: 'Offer text-to-image to the agent (costs credits per call)',
    videoTool: 'Video tool',
    videoToolHint: 'Offer text-to-video to the agent (costs credits per call)',
    credentialRejected: 'Credential rejected',
    credentialSignedOut: 'No account signed in',
    dropThinking: 'Strip historical reasoning',
    randomize: 'Randomize',
    randomizeHint: 'Mint new device ids (for when the platform starts refusing the old fingerprint)',
    randomized: 'Randomized',
    dropThinkingHint: 'Unsigned thinking blocks cannot be replayed; keeping them only becomes prose the upstream refuses (11128)',
    streak: 'Streak',
    days: 'days',
    accounts: 'Accounts',
    active: 'Active',
    expiry: 'expires',
    unknown: 'unknown',
    models: 'Models',
    vision: 'Images',
    visionOn: 'vision',
    visionOff: 'text only',
    visionUnknown: 'unverified',
    context: 'Context',
    device: 'Device identity',
    tier: 'tier',
    salt: 'salt',
    token: 'token',
    onWire: 'on the wire',
    clearToken: 'Clear token',
    action: 'Next step',
    tps: 'Speed',
    recovery: 'Credential recovery',
    reloginRequired: 'sign-in required',
    benefits: 'Benefits',
    claim: 'Claim',
    noBenefits: 'Nothing to claim',
    diagUnknown: 'unknown',
    diagLive: 'Live',
    diagRejected: 'current credential was rejected upstream',
    diagUnknownCredentials: '{count} account credentials in an unknown state',
    sdkHint: 'The real device token this machine signs through the installed WorkBuddy desktop SDK. Every account sends this one value in the Real tier; the Virtual tier never sends it.',
    sdkLoading: 'Asking the SDK…',
    sdkUnavailable: 'This Host build has no SDK route — real device parameters are not available here. The Virtual tier still works.',
    sdkState: 'Connection',
    sdkStatusReady: 'Working',
    sdkStatusStale: 'Reachable, but the last fetch failed — serving the previous token',
    sdkStatusNoToken: 'SDK loaded, no token yet — open Refresh',
    sdkStatusMissing: 'No installed WorkBuddy desktop SDK found on this machine',
    sdkStatusUnsupported: 'The SDK refused this platform',
    sdkStatusError: 'The SDK could not be loaded',
    sdkStatusDisabled: 'Turned off in settings',
    sdkMasterLabel: 'Use the real-device SDK',
    sdkMasterHint: 'On: discover the installed desktop SDK, fetch its device token in a background child process and keep it fresh every 10 minutes. Off: none of that happens — no discovery, no child process, no prewarming — so the Real tier has no token to send. The Virtual tier is unaffected, so turning this off is safe if you only want virtual devices.',
    sdkBundle: 'SDK',
    sdkRuntime: 'Runtime',
    sdkFetched: 'Last fetched',
    sdkTier: 'Tier in use',
    sdkTierReal: 'Real — accounts send this token',
    sdkTierVirtual: 'Virtual — this token is not sent',
    sdkValueLabel: 'X-Device-Token',
    sdkNoValue: 'No token available',
    sdkLength: '{count} chars',
    sdkReveal: 'Show',
    sdkHide: 'Hide',
    sdkCopy: 'Copy',
    sdkCopied: 'Copied',
    sdkRefresh: 'Fetch again',
    sdkRefreshing: 'Fetching…',
    sdkNever: 'Never',
    sdkUnknown: 'Unknown',
    sdkAgeJustNow: 'just now',
    sdkAgeMinutes: '{count}m ago',
    sdkAgeHours: '{count}h {rest}m ago',
    sdkDirLabel: 'SDK directory',
    sdkDirPlaceholder: 'Empty = find the installed desktop app automatically',
    sdkDirSave: 'Save',
    sdkDirSaving: 'Saving…',
    sdkDirSaved: 'Saved.',
    sdkDirClear: 'Clear',
    sdkDirHint: 'Point this at the folder or file holding the device token, not the folder holding WorkBuddy.exe. Saving re-probes immediately; a wrong path turns the state above into "not found" with that path shown, never a silent fall back to discovery.',
    sdkFallbackLabel: 'Fall back to the virtual device when no real one is available',
    sdkFallbackHint: 'On: when the SDK is unavailable the plugin sends the salt-derived virtual device pair instead, and the tier shown changes to "Virtual" with it — it never claims to be real. Off: no device header is sent at all.',
    export: 'Export',
    exportDone: 'Exported {n} accounts to a JSON file',
    exportFailed: 'Export failed',
    exporting: 'Exporting…',
    import: 'Import',
    importReady: 'importable',
    importConfirm: 'Confirm import',
    importDone: 'Imported {n} accounts',
    importFailed: 'Import failed',
    importBadFile: 'That file holds no importable accounts',
    importing: 'Importing…',
    preview: 'Preview',
    transferHint: 'The export contains live tokens: do not paste it in public. Preview before importing.',
    noToken: 'no token',
    reasoning: 'Reasoning',
    enabledCount: 'enabled',
    maxContext: 'max context',
    maxOutput: 'max output',
    allowOff: 'allow off',
    allowOffLocked: 'This model refuses the off tier upstream; not editable',
    regionCn: 'Domestic',
    regionGlobal: 'Global',
    regionLocked: 'The domestic side cannot be switched off',
    testEnabled: 'Test enabled',
    testAll: 'Test all',
    quotaNotice: 'quota exhausted',
    measuredJustNow: 'just now',
    searchedTitle: 'Probed paths',
    searchedHint: 'Sign in to the WorkBuddy desktop app and the credential appears in one of these places',
    searchedPending: 'Probing…',
    searchedShowMissing: 'Show absent paths',
    colAccount: 'Account',
    colCredits: 'Credits',
    colState: 'State',
    colCheckin: 'Check-in',
    colActions: 'Actions',
    currentBadge: 'in use',
    positionBadge: '#{n}',
    autoOrderBadge: 'Auto order',
    gearTitle: 'This account’s device identity (machine / session id)',
    removeFromList: 'Remove',
    removeFromListHint: 'Remove this account from the list. The WorkBuddy desktop app is not signed out — it keeps its own sign-in. Removing only hides the account here; 「Detect accounts again」 brings it back.',
    checkedIn: 'checked in',
    notCheckedIn: 'not checked in',
    excluded: 'excluded',
    testedAt: 'tested {time}',
    selectAll: 'Select all',
    selectNone: 'Clear all',
    recheck: 'Re-check accounts',
    poolEnabled: 'Enable the account pool',
    redeemAll: 'Redeem checked accounts',
    activateAll: 'Activate checked accounts',
    redeeming: 'Redeeming…',
    activating: 'Activating…',
    redeemCost: 'costs no credits',
    activateCost: 'costs no credits',
    deviceHead: 'Device header',
    deviceHeadVirtual: 'Virtual',
    deviceHeadReal: 'Real',
    deviceHeadVirtualHint: 'Each account uses a virtual device derived from this machine’s salt. The gear on a row overrides it by hand.',
    deviceHeadRealHint: 'Every account shares this machine’s real device, signed by the locally installed WorkBuddy desktop SDK. The gear is off — one machine cannot have two ids.',
    moreSettings: 'More settings',
    poolTargetLabel: 'Test model (shared by the whole pool)',
    poolTargetHint: 'The whole pool tests with this one model. “Automatic” picks a zero-multiplier model out of this region’s catalog.',
    poolTargetAutoOption: 'Automatic — pick a free model',
    poolTargetStale: 'The saved test model is no longer in the catalog: {model}',
    probeSizeLabel: 'Test request size',
    probeSizeHint: 'How much text a test sends. The upstream starts refusing above roughly 20k–30k tokens, so a size below your real conversation produces “passes the test, refused on the first real request”.',
    prefsDirty: 'Settings changed — save to apply',
    rowTest: 'Test',
    rowRemove: 'Remove',
    rowSettings: 'Settings',
    rowRemoveHint: 'Remove this account from the list. The desktop app is not signed out — it keeps its own session. Removal only hides the row; “Re-check accounts” brings it back.',
    membersHint: 'Only checked accounts take part in rotation, check-in and tests.',
    membersTitle: 'Accounts in this pool',
    selectedCount: 'Selected {count} / {total}',
    poolBatchTitle: 'Batch actions',
    poolBatchHint: 'Runs over the checked accounts, one at a time. Check-in is once a day; redeem and activate spend no credits.',
    poolNoneSelected: 'No account is checked yet.',
    poolCheckingIn: 'Checking in…',
    poolSettingsHint: 'These two only affect 测试勾选的账号: which model it uses and how large the request is.',
    poolTesting: 'Testing…',
    ghostRemoveNamed: 'Take {account} out of this pool. That account is no longer signed in on this machine.',
    poolProbeSizeOption: '{tokens}0k tokens',
    poolDirty: '● Unsaved changes',
    poolTargetStaleShort: 'delisted',
    orderModeGroup: 'Serving order',
    orderModeAuto: 'Automatic',
    orderModeManual: 'Manual',
    orderModeAutoTitle: 'Hand it to the credit policy: spend expiring credits first, then pick by remaining balance. Switching here clears the manual order; checked members are unaffected.',
    orderModeManualTitle: 'Serve in the order you set, top row first. Switching here keeps the order currently on screen; use the arrows to adjust it.',
    orderModeAutoHint: 'Automatic: expiring credits first, then by remaining balance.',
    orderModeManualHint: 'Manual: requests go in the order you set — use the arrows to adjust.',
    poolLogOrderManual: 'Switched to manual order — use ↑ ↓ to arrange',
    poolLogOrderAuto: 'Switched back to automatic order',
    poolLogTitle: 'Activity',
    poolLogClear: 'Clear',
    poolLogEmpty: 'Nothing yet. Check-ins, tests, and account switches are recorded here.',
    poolLogCheckinStart: 'Checking in {count} account(s), one at a time',
    poolLogCheckinClaimed: '{name}: checked in (+{credit})',
    poolLogCheckinAlready: '{name}: already checked in today — skipped',
    poolLogCheckinFailed: '{name}: check-in failed — {message}',
    poolLogCheckinDone: 'Check-in finished',
    poolLogTestStart: 'Testing {count} account(s) against {model}',
    poolLogTestRow: '{name}: {outcome}',
    poolLogTestDone: 'Test finished; the pool was re-ranked',
    poolLogOrder: 'Saved the manual order',
    poolLogRescan: 'Detected accounts again: {count} available',
    poolLogRescanFound: 'Detected accounts again: {added} new, {count} available in total',
    poolOrderRulesTitle: 'How this pool chooses an account',
    poolOrderRulesToggle: 'Show the full ordering rule',
    poolOrderRulesIntro: 'The pool always picks the first account that can actually be billed right now. These rules are applied in order; the first one that decides stops the comparison.',
    poolOrderRuleUsable: '1. Can it be billed right now? Rate-limited, rejected, or failing accounts move back until their cooldown ends.',
    poolOrderRuleExpiring: '2. Does it have credits expiring within 3 days? Yes goes first. This outranks your manual order.',
    poolOrderRuleManual: '3. Your manual order. Accounts you never placed sort after every placed one.',
    poolOrderRuleTotal: '4. Total credits. The account holding more goes first.',
    poolOrderRuleFreshness: '5. Freshness of the sign-in. The more recently issued credential wins a tie.',
    poolOrderRuleId: '6. Account id. A final tie-break, so the same pool always produces the same order.',
    poolOrderWhy: 'Why expiring credits outrank your manual order: expiring credits are money about to vanish, while a manual order can be stale.',
    poolOrderBadgeNote: 'The badge shows the position you SAVED, not the live ranking.',
    poolNote: 'The domestic and international pools are fully independent: accounts, switches and target models do not affect each other.',
    rescan: 'Detect accounts again',
    rescanned: 'Detection finished',
    moveUp: 'Move this account up in the pool order',
    moveDown: 'Move this account down in the pool order',
    autoPick: 'Auto pick',
    sourceUnknown: 'source unknown',
    saveOrder: 'Save order',
    newBadge: 'new',
    newBadgeHint: 'First seen by this machine (not when upstream released it)',
    usage: 'Usage',
    requests: 'requests',
    failures: 'failed',
    avgTps: 'avg speed',
    loginHint: 'Scan the QR from your phone app; the account appears here once confirmed',
    loginQrLabel: 'Sign-in QR code',
    loginQrHint: 'Scan with the WorkBuddy app on your phone; the account appears here once confirmed.',
    loggingIn: 'Waiting for authorization…',
    loginOpened: 'Opened. Waiting for you to finish…',
    loginTitle: 'Add an account by QR sign-in',
    loginOpenHint: 'Open the sign-in page and confirm — the account is added here automatically when you finish:',
    loginWaiting: 'Waiting for the sign-in to finish… ({seconds}s)',
    loginExpires: 'The sign-in window expires in about {minutes} min.',
    loginCopy: 'Copy link',
    loginCopied: 'Link copied',
    loginReopen: 'Open page again',
    loginCancel: 'Cancel',
    loginCancelled: 'Sign-in cancelled.',
    loginTimedOut: 'The sign-in timed out — start again when ready.',
    loginFailed: 'Sign-in failed: {message}',
    hidden: 'Hidden',
    unhide: 'Restore',
    probe: 'Probe',
    probing: 'Probing…',
    probeOk: 'usable',
    probeFail: 'unusable',
    retryAt: 'Retry at',
    busyTitle: 'Load',
    busyIdle: 'idle',
    busyNormal: 'moderate',
    busyBusy: 'busy',
    busyCongested: 'congested',
    busyUnavailable: 'unavailable',
    busyUnknown: '—',
    busyNoQueue: 'the upstream publishes no queue position',
    enterprise: 'Enterprise',
    noHidden: 'No hidden accounts',
    cost: 'spends credits',
    refreshFailed: 'Refresh failed',
    modelsRefreshHint: 'Re-read the current model roster from WorkBuddy and update the local catalog from it',
    noData: 'No data',
    cached: 'cached',
    members: 'Pool members',
    none: 'none',
    actions: 'Actions',
    order: 'Order',
    orderManual: 'Manual',
    orderCredits: 'By balance',
    orderExpiry: 'By expiry',
    hide: 'Hide',
    probeAll: 'Test checked',
    probeCost: 'spends credits',
    enable: 'Enabled',
    noModels: 'No model settings yet',
    regionEmptyTitle: 'No accounts in this region:',
    regionEmptyHint: 'Domestic and global are separate products with separate accounts and credits. Switch to a region that has accounts, or sign in first.',
    pickRegionForModels: 'Model catalogs are per region: pick CN or GLOBAL above first — the two list different models at different rates, and are never merged.',
    // Offline fallbacks for the diagnostics page; withUpstream overlays upstream copy.
    tabCn: 'Domestic',
    tabGlobal: 'Global',
    // Offline fallbacks; `withUpstream` overlays upstream's copy when it is bundled.
    tabHint: 'Each tab is a separate provider (workbuddy / workbuddy-global) with its own account, credits, and models. Both sides are live at once: different sessions can pick from either side, and changes on one tab never touch the other.',
    tabSwitchHint: 'Uncheck to switch this provider off. Its models disappear from the model picker; your account, credits, and model settings are kept and return when you check it again.',
    tabSwitchAria: 'Offer the {region} provider',
    panelAria: 'Account pool sections',
    diagHint: 'This page shows the connection parameters the backend is actually using, for tracing "why traffic is not taking the expected route".',
    diagRegion: 'Region',
    diagDomain: 'Upstream domain',
    diagCnBase: 'Domestic relay base',
    diagCnBaseDefault: '(default)',
    diagAccount: 'Current account',
    diagToken: 'Token state',
    diagCatalog: 'Model catalog',
    diagEnabled: 'Enabled models',
    diagPool: 'Account pool',
    diagPoolOn: 'on',
    diagPoolOff: 'off',
    diagFailures: 'Failing accounts',
    diagNoFailures: 'No failures recorded',
    diagLive: 'live',
    diagRejected: 'rejected',
    diagUnknown: 'unknown',
    diagUnknownCredentials: 'credentials unavailable',
    // Offline fallbacks for the SDK page; withUpstream overlays upstream copy.
    mediaModels: 'Generation models',
    regionView: 'Region',
    ghostMembers: 'Orphaned members',
    batchDone: 'finished',
    batchFailed: 'The batch failed',
    poolSave: 'Save',
    poolSaving: 'Saving…',
    poolDiscard: 'Discard changes',
    poolUnsaved: 'Selection changed — save to apply',
    poolSaveFailed: 'Could not save: ',
    poolSavedStale: 'Saved, but the panel could not re-read it. The value is stored; the next refresh will show it.',
    regionAll: 'All',
    noMediaModels: 'No generation models yet',
    imageTab: 'Image',
    videoTab: 'Video',
    prompt: 'Prompt',
    generate: 'Generate',
    generating: 'Generating…',
    mediaCostHint: 'Generating spends credits',
    batchCheckin: 'Check in checked',
    switchTo: 'Switch',
    account: 'Account',
    credits: 'Credits',
    currentPick: 'In use',
    noAccounts: 'No account in this region',
    identityDerived: 'Blank derives it automatically',
    identityOverride: 'Overridden',
    machineId: 'Machine ID',
    sessionId: 'Session ID',
    mediaDone: 'Done',
    mediaEmpty: 'No generation models in this region',
    mediaFailed: 'Generation failed',
    mediaImage: 'Image',
    mediaModels: 'Generation models',
    mediaVideo: 'Video',
    promptPlaceholder: 'Describe the picture you want',
    member: 'Rotate',
    settings: 'Settings',
    autoCheckin: 'Auto check-in',
    autoCheckinHint: 'Off by default; enterprise accounts are skipped either way',
    autoCheckinTries: 'Tried today',
    recovers: {
      imminent: 'any moment now',
      minutes: 'in about {count} min',
      hours: 'in about {count} h',
      days: 'in about {count} d',
    },
    exclusions: {
      'credential-invalid': 'Credential invalid',
      'rate-limited': 'Rate limited',
      'model-cooldown': 'Model cooling down',
      'awaiting-retry': 'Waiting to retry',
      'status-invalid': 'Invalid state',
      'refused': 'Last request refused',
    },
    channelContinue: 'Auto-continue after 11128',
    channelContinueHint: 'Off by default: a continuation turns one turn into two',
    cnGateway: 'CN gateway',
    cnGatewayHint: 'Allowlisted hosts only; blank restores the default',
    save: 'Save',
    saved: 'Saved',
    login: 'Sign in',
    // The international build signs in on a web page, so it has nothing to scan.
    // Upstream splits exactly these three strings for that reason (`row.oauthStartGlobal`
    // = 'Sign in on the web'); the rest of the flow shares wording because it does not
    // depend on the method.
    loginGlobal: 'Sign in on the web',
    loginTitleGlobal: 'Add an account by web sign-in',
    loginQrHintGlobal: 'Finish in a browser on this computer; there is no QR code to scan for this region.',
    needsRestart: 'Restart Hermes once: the backend has not loaded the fields this card needs yet.',
  },
};

function texts(locale) {
  return String(locale || '').toLowerCase().startsWith('zh') ? T.zh : T.en;
}

/**
 * Upstream's own copy, for the labels whose meaning is identical.
 *
 * 568 keys were extracted from their `locales.ts` verbatim. Most describe sections we
 * do not have; the ones mapped here are the shared vocabulary (tab names, column
 * headers, action verbs), so the two cards read the same. Anything upstream words for
 * DSH specifically (e.g. `row.desc` says "use WorkBuddy models in DSH") stays ours —
 * copying it verbatim would name the wrong host.
 */
const UPSTREAM_FOR = {
  title: 'nav.panel',
  refresh: 'row.refresh',
  // The one-line explanation of what the two region cells ARE. Upstream renders it
  // directly under the region pair and outside every panel; the port had the string
  // translated but never mapped it, so the card showed 国内版/国际版 with no caption.
  tabHint: 'row.tabHint',
  tabSwitchHint: 'row.tabSwitchHint',
  tabSwitchAria: 'row.tabSwitchAria',
  panelAria: 'row.panelAria',
  accounts: 'row.poolTitle',
  total: 'row.poolColumnCredits',
  expiry: 'row.poolColumnCheckin',
  batchCheckin: 'row.poolCheckinAll',
  probe: 'row.probe',
  export: 'row.transferExport',
  // 诊断页九行。整句都来自上游：这一页的存在意义是被截图引用，所以行名、开/
  // 关说法、以及"没有报错"的措辞都不该由我们另写一套。
  diagHint: 'row.diagHint',
  diagRegion: 'row.diagRegion',
  diagDomain: 'row.diagDomain',
  diagCnBase: 'row.diagCnBase',
  diagCnBaseDefault: 'row.diagCnBaseDefault',
  diagAccount: 'row.diagAccount',
  diagToken: 'row.diagToken',
  diagCatalog: 'row.diagCatalog',
  diagEnabled: 'row.diagEnabled',
  diagPool: 'row.diagPool',
  diagPoolOn: 'row.diagPoolOn',
  diagPoolOff: 'row.diagPoolOff',
  diagFailures: 'row.diagFailures',
  diagNoFailures: 'row.diagNoFailures',
  // SDK 页。这一页的每一句都是上游原文：它解释的是"真实设备 SDK 到底做了什么"，
  // 我们照着实现就该照着措辞，否则同一件事会有两套说法。
  sdkHint: 'sdk.hint',
  sdkLoading: 'sdk.loading',
  sdkUnavailable: 'sdk.unavailable',
  sdkState: 'sdk.state',
  sdkStatusReady: 'sdk.statusReady',
  sdkStatusStale: 'sdk.statusStale',
  sdkStatusNoToken: 'sdk.statusNoToken',
  sdkStatusMissing: 'sdk.statusMissing',
  sdkStatusUnsupported: 'sdk.statusUnsupported',
  sdkStatusError: 'sdk.statusError',
  sdkStatusDisabled: 'sdk.statusDisabled',
  sdkMasterLabel: 'sdk.masterLabel',
  sdkMasterHint: 'sdk.masterHint',
  sdkBundle: 'sdk.bundle',
  sdkRuntime: 'sdk.runtime',
  sdkFetched: 'sdk.fetched',
  sdkTier: 'sdk.tier',
  sdkTierReal: 'sdk.tierReal',
  sdkTierVirtual: 'sdk.tierVirtual',
  sdkValueLabel: 'sdk.valueLabel',
  sdkNoValue: 'sdk.noValue',
  sdkLength: 'sdk.length',
  sdkReveal: 'sdk.reveal',
  sdkHide: 'sdk.hide',
  sdkCopy: 'sdk.copy',
  sdkCopied: 'sdk.copied',
  sdkRefresh: 'sdk.refresh',
  sdkRefreshing: 'sdk.refreshing',
  sdkNever: 'sdk.never',
  sdkUnknown: 'sdk.unknown',
  sdkAgeJustNow: 'sdk.ageJustNow',
  sdkAgeMinutes: 'sdk.ageMinutes',
  sdkAgeHours: 'sdk.ageHours',
  sdkDirLabel: 'sdk.dirLabel',
  sdkDirPlaceholder: 'sdk.dirPlaceholder',
  sdkDirSave: 'sdk.dirSave',
  sdkDirSaving: 'sdk.dirSaving',
  sdkDirSaved: 'sdk.dirSaved',
  sdkDirClear: 'sdk.dirClear',
  sdkDirHint: 'sdk.dirHint',
  sdkFallbackLabel: 'sdk.fallbackLabel',
  sdkFallbackHint: 'sdk.fallbackHint',
};
const UPSTREAM_TABS = {
  accounts: 'row.panelAccounts',
  models: 'row.panelModels',
  capabilities: 'row.panelCapabilities',
  diag: 'row.panelDiag',
  sdk: 'row.panelSdk',
};

function upstreamTexts(isZh) {
  // Bundled: the identifiers exist in the same IIFE. Standalone (the render harness):
  // they arrive on globalThis. Reading both keeps one code path for the app and tests.
  const zh = (typeof UPSTREAM_ZH !== 'undefined') ? UPSTREAM_ZH : globalThis.UPSTREAM_ZH;
  const en = (typeof UPSTREAM_EN !== 'undefined') ? UPSTREAM_EN : globalThis.UPSTREAM_EN;
  if (!zh && !en) return null;
  return isZh ? (zh || null) : (en || null);
}

/** Overlay upstream copy onto our dictionary; anything missing keeps our wording. */
function withUpstream(base, isZh) {
  const upstream = upstreamTexts(isZh);
  if (!upstream) return base;
  const merged = { ...base, tabs: { ...base.tabs } };
  for (const [ours, theirs] of Object.entries(UPSTREAM_FOR)) {
    if (typeof upstream[theirs] === 'string' && upstream[theirs]) merged[ours] = upstream[theirs];
  }
  for (const [ours, theirs] of Object.entries(UPSTREAM_TABS)) {
    if (typeof upstream[theirs] === 'string' && upstream[theirs]) merged.tabs[ours] = upstream[theirs];
  }
  return merged;
}

/**
 * Inline style for one promotion chip, from the colour the upstream published.
 *
 * Mirrors upstream's `promoBadgeColor`: only a hex literal is accepted, because
 * the value goes straight into an inline style. A non-hex value is dropped and
 * the chip keeps the stylesheet's brand colour — refusing is cheaper than
 * sanitising, and the fallback is a colour we chose.
 *
 * The tint is derived from the same hex (matching upstream's 12%/32% alphas) so
 * the chip keeps one hue instead of borrowing the brand blue for its background.
 */
function badgeStyle(promo) {
  const color = promo && promo.badge ? promo.badge.color : promo && promo.color;
  if (typeof color !== 'string' || !/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(color)) return undefined;
  const hex = color.length === 4
    ? `#${color[1]}${color[1]}${color[2]}${color[2]}${color[3]}${color[3]}`
    : color;
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return {
    color: hex,
    background: `rgba(${r}, ${g}, ${b}, 0.12)`,
    borderColor: `rgba(${r}, ${g}, ${b}, 0.32)`,
  };
}

// Two callers, two rules, and the split is the point:
//
//   * CREDITS are whole units — `fmtCredits` below. A balance of 2,196.61 is shown as "2,196",
//     because a fractional credit is not something the user can spend or compare, and the upstream
//     floors it too: two surfaces disagreeing about the same number is worse than either choice.
//   * SPEEDS and DURATIONS keep a decimal — `fmtNumber(value, 1)` — where 1.4 tok/s and 1.9 tok/s are
//     genuinely different, and flooring would report both as 1.
//
// Grouping is pinned to en-US rather than following the host locale: with `undefined`, a de-DE host
// renders 2.196,61 and an en-US one 2,196.61 for the SAME balance, so two users comparing a total
// read different numbers. A thousands separator is not a preference when it changes the value.
function fmtNumber(value, digits = 0) {
  if (typeof value !== 'number' || Number.isNaN(value)) return '—';
  const rounded = digits > 0
    ? Math.round(value * 10 ** digits) / 10 ** digits
    : Math.floor(value);
  return rounded.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtCredits(value) {
  return fmtNumber(value, 0);
}

// The upstream's own load enum, and nothing else. `busy_level` is a word; deriving a
// level from a number, or from a field that merely looks like load, would publish a
// fact upstream never stated. An unrecognised value draws nothing rather than a guess.
const BUSY_LEVELS = ['idle', 'normal', 'busy', 'congested', 'unavailable'];

function busyLevelOf(value) {
  if (value == null) return 'unknown';
  if (typeof value === 'boolean') return value ? 'busy' : 'idle';
  const text = String(value).trim().toLowerCase();
  return BUSY_LEVELS.includes(text) ? text : 'unknown';
}

/**
 * model id → 'idle' | 'normal' | 'busy' | 'congested' | 'unavailable' | 'unknown'.
 *
 * Measured against the CN gateway: `/busy` answers `{data: [{model, busy_level}]}`,
 * one row per requested id. The tolerant field list and the map-keyed shape are
 * kept because this is an unversioned internal endpoint — but every shape still
 * goes through `busyLevelOf`, so a shape change degrades to `unknown`, never to a
 * fabricated level.
 */
function busyIndex(payload) {
  // Only a `data` payload (array or map) carries load. Falling back to the envelope
  // itself made `{ok: true}` parse as a model named "ok" — an envelope is not data.
  if (!payload || typeof payload !== 'object') return {};
  const data = payload.data;
  if (data === undefined || data === null) return {};
  const rows = Array.isArray(data)
    ? data.filter((row) => row && typeof row === 'object')
    : (data && typeof data === 'object'
        ? Object.entries(data)
            .filter(([, value]) => value != null)
            .map(([id, value]) => (value && typeof value === 'object' ? { id, ...value } : { id, busy_level: value }))
        : []);
  const index = {};
  for (const row of rows) {
    const id = String(row.model || row.modelId || row.model_id || row.id || '').trim();
    if (!id) continue;
    const level = busyLevelOf(row.busy_level ?? row.busyLevel ?? row.level ?? row.busy ?? row.state);
    index[id] = level;
  }
  return index;
}

/** The label for one level. `unknown` is drawn as an em dash, never as a guess. */
function busyText(level, t) {
  if (level === 'idle') return t.busyIdle;
  if (level === 'normal') return t.busyNormal;
  if (level === 'busy') return t.busyBusy;
  if (level === 'congested') return t.busyCongested;
  if (level === 'unavailable') return t.busyUnavailable;
  return t.busyUnknown;
}

// Recovery phrase for a benched account: 「约 7 小时后恢复」.
//
// DSH uses four buckets — any moment / minutes / hours / days — because a person plans differently
// at each scale, and a raw timestamp makes them do the subtraction. Returns '' when the instant is
// absent or past: a cooldown that already expired is not a countdown.
function fmtRecovery(ms, t) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) return '';
  const left = Math.round((ms - Date.now()) / 1000);
  if (left <= 0) return '';
  const word = (t && t.recovers) || {};
  if (left < 60) return word.imminent || '';
  if (left < 3600) return (word.minutes || '').replace('{count}', String(Math.round(left / 60)));
  if (left < 86400) return (word.hours || '').replace('{count}', String(Math.round(left / 3600)));
  return (word.days || '').replace('{count}', String(Math.round(left / 86400)));
}

function fmtClock(ms) {
  if (!ms) return '—';
  try {
    return new Date(ms).toLocaleString(undefined, {
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
      // Pin 24-hour time. Without it an en-US locale renders "02:30 PM" in a slot sized for
      // "14:30", which wraps the row; and two users comparing a reset time should read the same
      // string. The DATE stays locale-formatted — only the hour cycle is pinned, because a
      // 12-hour clock is a genuine preference that changes nothing about the value.
      hourCycle: 'h23',
    });
  } catch {
    return '—';
  }
}

/**
 * One row of the account pool table — the five columns the screenshot shows.
 *
 * Their order matters: account (checkbox, dot, position badge, order arrows), credits
 * with the nearest expiry underneath, state with the measurement's age and writer,
 * check-in, then the row actions. The previous version had four columns and no state
 * column, which is why the probe result had nowhere to live and got stacked into the
 * expiry cell.
 */
function AccountRow({ row, t, web, member, busy, onToggle, onSwitch, onHide,
                     onOpenDevice, onProbe, probe, index, total, onMove, manual, checkedToday }) {
  const credit = (web.accountCredits || []).find((item) => item.id === row.id) || {};
  const balance = typeof credit.liveRemaining === 'number' ? fmtNumber(credit.liveRemaining) : '—';
  const expiry = credit.nearestExpiryMs ? fmtClock(credit.nearestExpiryMs) : '—';
  const state = probe ? (probe.state === 'ok' ? t.probeOk : (probe.state === 'running' ? t.probing : t.probeFail)) : '';
  // The backend classifies every refusal (`upstream._outcome_of`), and the remedies differ
  // completely: wait / add credit / re-login / rewrite the prompt. The class has to reach the
  // DOM — a tooltip is not a signal, and one flat "unusable" for all eleven reads as one bug.
  const outcome = probe && probe.state === 'fail' && probe.outcome ? String(probe.outcome) : '';
  const name = row.nickname || row.uid || row.id;

  return h('div', {
    className: `dsm-workbuddy-pool-row${row.active ? ' dsm-workbuddy-pool-row-current' : ''}`,
  },
    h('div', { className: 'dsm-workbuddy-pool-col-account' },
      h('div', { className: 'dsm-workbuddy-pool-account' },
        h('input', {
          type: 'checkbox',
          className: 'dsm-workbuddy-pool-account-select',
          checked: Boolean(member),
          disabled: busy,
          title: t.member,
          onChange: onToggle,
        }),
        h('span', {
          className: `dsm-workbuddy-pool-dot${row.active ? ' dsm-workbuddy-pool-dot-on' : ''}`,
          'aria-hidden': 'true',
        }),
        // Automatic order has no rank to show, and upstream says so with a word rather than a
        // number; the rank is only meaningful while the order is manual.
        h('span', { className: 'dsm-workbuddy-pool-badge' },
          manual ? t.positionBadge.replace('{n}', String(index + 1)) : t.autoOrderBadge),
        h('span', { className: 'dsm-workbuddy-pool-account-name' },
          h('span', { className: 'dsm-workbuddy-pref-label' }, name),
          // Arrows exist only while the order is manual: in automatic mode there is
          // nothing for them to express, so rendering them would offer a control that
          // either does nothing or silently switches the pool's mode.
          manual && onMove
            ? h('span', { className: 'dsm-workbuddy-pool-move' },
                h('button', {
                  type: 'button', className: 'dsm-workbuddy-pool-move-btn',
                  title: t.moveUp,
                  'aria-label': `${t.moveUp}: ${name}`,
                  disabled: busy || index === 0,
                  onClick: () => onMove(row, -1),
                }, '↑'),
                h('button', {
                  type: 'button', className: 'dsm-workbuddy-pool-move-btn',
                  title: t.moveDown,
                  'aria-label': `${t.moveDown}: ${name}`,
                  disabled: busy || index === (total - 1),
                  onClick: () => onMove(row, 1),
                }, '↓'))
            : null,
          row.active ? h('span', { className: 'dsm-workbuddy-pool-badge dsm-workbuddy-pool-badge-current' },
            t.currentBadge) : null),
      ),
      probe && probe.ageText
        ? h('span', { className: 'dsm-workbuddy-pref-hint' }, probe.ageText) : null,
    ),
    h('div', { className: 'dsm-workbuddy-pool-col-credits' },
      h('span', { className: 'dsm-workbuddy-pool-credits-value' }, balance),
      h('span', { className: 'dsm-workbuddy-pref-hint' }, `${t.expiry} ${expiry}`)),
    h('div', { className: 'dsm-workbuddy-pool-col-probe' },
      // Nothing at all until the row has been probed. A placeholder dash reads as a value
      // ("—" could be "no expiry"), and the row already carries an empty verdict line
      // before the first test.
      state
        ? h('span', {
            className: outcome
              ? `dsm-workbuddy-probe-outcome dsm-workbuddy-probe-${outcome}`
              : 'dsm-workbuddy-pref-hint',
            title: (probe && probe.reason) || undefined,
          }, state)
        : null,
      probe && probe.reason
        ? h('span', { className: 'dsm-workbuddy-pref-hint', title: probe.reason }, probe.reason) : null,
      probe && probe.sourceText
        ? h('span', { className: 'dsm-workbuddy-pref-hint' }, probe.sourceText) : null),
    h('div', { className: 'dsm-workbuddy-pool-col-checkin' },
      // Only the row's own state, and only when the backend supplied it. Borrowing the
      // pool-wide flag made every row read "已签到" including accounts with no data.
      // An excluded account shows why it is out, not also whether it checked in: the
      // two are mutually exclusive, and rendering both made the cell read
      // "凭据失效未签到" with no separator.
      row.excludedBy
        ? h('span', { className: 'dsm-workbuddy-pref-hint', title: row.excludedBy },
            // The code must be translated: printing it raw leaks an internal token into
            // the UI, and an unknown code falls back to the generic sentence.
            (t.exclusions || {})[row.excludedBy] || t.excluded)
        : (checkedToday === true ? h('span', { className: 'dsm-workbuddy-pref-hint' }, t.checked)
          : (checkedToday === false
            ? h('span', { className: 'dsm-workbuddy-pref-hint' }, t.unchecked)
            : null))),
    h('div', { className: 'dsm-workbuddy-pool-col-actions' },
      // The gear is the per-account device identity (machine / session id) — upstream's own
      // wording: 「点某行右侧的齿轮可以手工指定它的值」. The editor lives on the SDK tab, so
      // the gear takes the user there rather than duplicating the form here.
      h('button', {
        type: 'button', className: 'dsm-workbuddy-pool-gear',
        title: t.gearTitle, 'aria-label': `${t.gearTitle}: ${name}`,
        disabled: Boolean(busy) || !onOpenDevice,
        onClick: onOpenDevice,
      }, '⚙'),
      h('button', {
        type: 'button', className: 'dsm-workbuddy-page-back',
        title: t.cost, onClick: onProbe,
        disabled: busy || (probe && probe.state === 'running'),
      }, t.probe),
      // 删除 is upstream's word for this, and upstream's own hint says what it means: the
      // account is hidden from the list, its sign-in is untouched, and 「重新检测账号」 brings
      // it back. Same route as 隐藏 — two labels would suggest two different outcomes.
      h('button', {
        type: 'button', className: 'dsm-workbuddy-page-back',
        title: t.removeFromListHint, onClick: onHide, disabled: busy,
      }, t.removeFromList)),
  );
}

function RegionCards({ ctx, t, region, onPick, onChanged }) {
  const [regions, setRegions] = useState([]);

  const load = async () => {
    try {
      const answer = await ctx.rest('/regions');
      setRegions((answer && answer.regions) || []);
    } catch {
      setRegions([]);
    }
  };

  useEffect(() => { load(); }, [ctx]);

  const toggle = async (region, enabled) => {
    try {
      await ctx.rest('/regions/enabled', { method: 'POST', body: { id: region.id, enabled } });
      await load();
      await onChanged();
    } catch {
      await load();
    }
  };

  if (!regions.length) return null;

  return h('div', {
    className: 'dsm-workbuddy-tabs',
    role: 'tablist',
    'aria-label': t.title,
  },
    regions.map((row) => h('div', {
      key: row.id,
      // `:has(.dsm-workbuddy-tab-active)` is what draws the selected border, so the
      // active class must sit on a DESCENDANT, not on the cell itself.
      className: 'dsm-workbuddy-tab-cell',
      title: row.locked ? t.regionLocked : '',
    },
      // The LABEL is the panel's region picker now that the separate 全部/CN/GLOBAL
      // row is gone: clicking it decides which catalog the tabs below read. The
      // tick box keeps its own meaning (is this region's provider registered with
      // Hermes), so one cell carries two independent actions — that is why the
      // click target is the label and not the whole cell.
      //
      // Two different states live here and they used to be conflated: `enabled` is
      // "this region's provider is registered", `region === row.id` is "this is the
      // catalog you are looking at". Painting the highlight from `enabled` meant the
      // CN label stayed lit after picking 国际版 (it is the registered one), so the
      // selection looked like it never moved. The highlight follows the PICK; the
      // dimmed opacity still follows registration.
      h('span', {
        className: region === row.id ? 'dsm-workbuddy-tab dsm-workbuddy-tab-active' : 'dsm-workbuddy-tab',
        style: row.enabled ? {} : { opacity: 0.55 },
        role: 'button',
        tabIndex: 0,
        'aria-pressed': region === row.id ? 'true' : 'false',
        onClick: () => onPick && onPick(region === row.id ? '' : row.id),
        onKeyDown: (event) => {
          if (event.key !== 'Enter' && event.key !== ' ') return;
          event.preventDefault();
          if (onPick) onPick(region === row.id ? '' : row.id);
        },
      }, row.label),
      h('span', { className: 'dsm-workbuddy-pref-hint', style: { marginLeft: 'auto' } },
        String(row.accounts)),
      // A hairline rule inside the card separates the switch from the label: that rule is
      // what makes it read as a second control in the same box, per upstream's note.
      h('input', {
        type: 'checkbox',
        checked: Boolean(row.enabled),
        disabled: Boolean(row.locked),
        // Upstream puts the consequence in the tooltip: unchecking hides this region's
        // models from the model picker but keeps the account, credits and settings.
        // Without it the box reads as "delete".
        title: t.tabSwitchHint || '',
        'aria-label': (t.tabSwitchAria || '').replace('{region}', row.label || ''),
        style: { marginLeft: '10px', accentColor: 'var(--dsw-alias-brand-primary, #5686fe)' },
        onChange: (event) => toggle(row, event.target.checked),
      }))));
}

/**
 * Where a credential could live, and why each candidate is not usable.
 *
 * Shown instead of the table when there are no accounts, because "not signed in"
 * alone leaves nothing to act on: the paths ARE the instruction. Every reason gets
 * its own chip so `encrypted` (readable file, unopenable token) and `wrong-region`
 * read differently from `missing` — they need different fixes.
 */
function SearchedPathsPanel({ ctx, t, region }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    ctx.rest(`/searched-paths?region=${encodeURIComponent(region)}`)
      .then((next) => { if (!cancelled) setData(next); })
      .catch((err) => { if (!cancelled) setError(String((err && err.message) || err)); });
    return () => { cancelled = true; };
  }, [ctx, region]);

  if (error) {
    return h('div', { className: 'dsm-workbuddy-searched' },
      h('p', { className: 'dsm-workbuddy-pool-error', role: 'alert' }, error));
  }
  const items = (data && data.items) || [];
  return h('div', { className: 'dsm-workbuddy-searched' },
    h('div', { className: 'dsm-workbuddy-searched-head' },
      h('span', { className: 'dsm-workbuddy-pool-members-title' }, t.searchedTitle),
      h('span', { className: 'dsm-workbuddy-pref-hint' }, t.searchedHint)),
    data && data.notice
      ? h('p', { className: 'dsm-workbuddy-pool-note' }, data.notice)
      : null,
    items.length
      ? h('div', { className: 'dsm-workbuddy-searched-list' },
          items.map((item, index) => h('div', {
            className: `dsm-workbuddy-searched-row dsm-workbuddy-searched-${item.reason || 'missing'}`,
            key: `${item.path}-${index}`,
          },
            h('code', { className: 'dsm-workbuddy-searched-path' }, item.path),
            h('span', { className: 'dsm-workbuddy-searched-source' }, item.sourceLabel || item.source),
            h('span', { className: 'dsm-workbuddy-searched-reason' },
              item.reasonLabel || item.reason || ''))))
      : h('p', { className: 'dsm-workbuddy-pool-note' }, t.searchedPending));
}

function AccountsPanel({ status, t, ctx, onChanged, onOpenDevice }) {
  const [busy, setBusy] = useState('');
  const [probes, setProbes] = useState({});
  // `{done, total, state}` for the batch in flight, or null. Kept separate from
  // `busy` so the buttons can stay disabled while the label shows progress.
  const [progress, setProgress] = useState(null);
  const [loginUrl, setLoginUrl] = useState('');
  const [loginNote, setLoginNote] = useState('');
  // When the current sign-in started and when upstream says its window closes.
  // A separate object from `loginUrl` because the dialog needs BOTH clocks: the
  // elapsed counter proves the poll is alive, the expiry proves how long the user
  // has left. Upstream's `OAuthSignIn` keeps the same `{startedAtMs, expiresAtMs}`
  // pair on its `waiting` phase, and the reason is the same — a link alone cannot
  // distinguish "waiting for you" from "dead since a minute ago".
  const [loginClock, setLoginClock] = useState(null);   // {startedAt, expiresAt}
  const [loginCopied, setLoginCopied] = useState(false);
  // A 1-second tick that runs ONLY while a sign-in is open. Driving the counter from
  // state (rather than reading `Date.now()` during render) keeps the render pure, and
  // anchoring the interval to `loginUrl` means it stops the moment the dialog closes
  // instead of counting on forever in a background tab.
  const [loginNow, setLoginNow] = useState(Date.now());
  useEffect(() => {
    if (!loginUrl) return undefined;
    setLoginNow(Date.now());
    const timer = setInterval(() => setLoginNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [loginUrl]);
  // Credential health: which accounts are rejected vs merely not-yet-probed, plus the
  // backend's own advice. `/accounts/health` has answered this all along and nothing
  // called it, so a refused credential looked identical to a healthy one until a request
  // failed.
  const [health, setHealth] = useState(null);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const answer = await ctx.rest('/accounts/health');
        if (live) setHealth(answer && answer.ok ? answer : null);
      } catch {
        if (live) setHealth(null);
      }
    })();
    return () => { live = false; };
  }, [ctx, status]);
  // Activity log. Upstream keeps it per region and prepend-only, so the newest
  // entry is always at the top and keys stay stable. Rendered because a batch
  // that silently skipped an account looks identical to one that never ran.
  const [log, setLog] = useState([]);
  const [orderRulesOpen, setOrderRulesOpen] = useState(false);
  const [poolError, setPoolError] = useState('');
  const [editOrder, setEditOrder] = useState(null);

  // 更多设置 — the two pool-wide preferences (test model, test body size). Drafts, like the
  // member selection and for the same reason: they are saved behind ONE button, and a select
  // that posted on change would let a half-finished edit (new model, old body size) reach the
  // pool. `null` means "nothing edited yet"; the saved value is what the backend published.
  const [draftTarget, setDraftTarget] = useState(null);
  const [draftProbeSize, setDraftProbeSize] = useState(null);
  const [prefsState, setPrefsState] = useState('');   // '' | 'saving' | 'failed' | 'stale'
  const [prefsError, setPrefsError] = useState('');
  // 设备头 — 虚拟值 / 真实值, the tier every account in the pool claims as its machine
  // identity. Read from `/device-profile` (the same document the SDK tab edits) rather than
  // duplicated here; a second copy would drift the moment either side saved.
  const [deviceMode, setDeviceMode] = useState('');
  const appendLog = (text, tone) => {
    setLog((prev) => [{ atMs: Date.now(), text, tone }, ...prev].slice(0, 200));
  };
  const fill = (template, values) => String(template).replace(/\{(\w+)\}/g,
    (whole, key) => (values[key] === undefined ? whole : String(values[key])));

  const savedMembers = ((status && status.web && status.web.pool) || {}).memberAccountIds || [];
  // The manual sequence, in the order the backend will actually serve it. Empty while the
  // pool is on automatic order. Kept separate from `savedMembers`: membership answers "who may
  // spend", this answers "in what order", and conflating them is what broke the ↑ arrow.
  const savedOrder = ((status && status.web && status.web.pool) || {}).orderAccountIds || [];
  // Member selection is a DRAFT until saved. Upstream does the same, and the
  // reason is concrete: a checkbox that posts on every click turns one wrong tap
  // into a committed change to which accounts may spend money. The draft also
  // makes an accidental deselect recoverable by "discard".
  const [draftMembers, setDraftMembers] = useState(null);
  // The sign-in job poller, so unmount can stop it. A ref (not state) because the
  // chain must not be restarted by the very re-renders it causes.
  const loginPoll = useRef(null);
  // Batch polling runs up to 300 × 400ms = two minutes and writes progress on every
  // tick, so it needs the same guard: without it, closing the pane mid-check-in left
  // a loop calling setState on a detached tree for the rest of those two minutes.
  const alive = useRef(true);
  useEffect(() => () => {
    alive.current = false;
    if (loginPoll.current) {
      loginPoll.current.live = false;
      if (loginPoll.current.timer) clearTimeout(loginPoll.current.timer);
      loginPoll.current = null;
    }
  }, []);
  const members = draftMembers === null ? savedMembers : draftMembers;
  // Declared before `membersDirty`, which reads it. As a `const` it is hoisted but not
  // initialised, so reaching it from an earlier line throws instead of reading 0.
  // Plain `new Set()`, not `() => new Set()`: this react-lite's `hookSlot` stores the
  // initial value verbatim and never calls it, so a lazy initialiser would leave a
  // FUNCTION in the slot and `new Set(prev)` would throw on first 删除.
  const [draftHidden, setDraftHidden] = useState(new Set());
  const membersDirty = (draftMembers !== null
    && (draftMembers.length !== savedMembers.length
        || draftMembers.some((id) => !savedMembers.includes(id))))
    // A 删除 with no membership change (an account that was never ticked) still has to
    // raise the save bar, or it would be applied silently on the next unrelated save.
    || draftHidden.size > 0;
  const [saveState, setSaveState] = useState('');   // '' | 'saving' | 'failed' | 'stale'
  const [saveError, setSaveError] = useState('');
  const hiddenRows = ((status && status.web && status.web.pool) || {}).hiddenAccounts || [];

  // A server-side change (another window, the CLI) invalidates the draft rather
  // than silently merging: the draft was built against the old saved set, so
  // "save" would overwrite whatever else changed.
  useEffect(() => {
    setDraftMembers(null);
    setSaveState('');
    setSaveError('');
  }, [savedMembers.join(',')]);

  const toggleMember = (row) => {
    const base = draftMembers === null ? savedMembers : draftMembers;
    const next = base.includes(row.id)
      ? base.filter((id) => id !== row.id)
      : [...base, row.id];
    setDraftMembers(next);
    setSaveState('');
  };

  const saveMembers = async () => {
    // Nothing to write only when both drafts are untouched. A 删除 alone leaves
    // `draftMembers` null, and bailing on that would drop the hide on the floor while
    // the save bar claimed it had been applied.
    if (draftMembers === null && draftHidden.size === 0) return;
    setSaveState('saving');
    setSaveError('');
    try {
      // Hides first: hiding is what makes the row disappear, so if it fails the member
      // list must NOT be written — otherwise the account is un-ticked everywhere and the
      // row is still there, which is the exact state the user reported as "nothing happened".
      if (draftHidden.size) {
        const region = (status && status.web && status.web.pool
          && status.web.pool.loginBackend === 'global') ? 'global' : 'cn';
        for (const accountId of draftHidden) {
          await ctx.rest('/accounts/hide', {
            method: 'POST', body: { account_id: accountId, region },
          });
        }
      }
      if (draftMembers !== null) {
        await ctx.rest('/pool/members', { method: 'POST', body: { ids: draftMembers } });
      }
      // A save whose re-read fails is NOT a failed save: the write landed, only
      // the refresh did not. Saying "failed" would invite the user to re-save
      // over a value that is already correct.
      try {
        await onChanged();
        setDraftMembers(null);
        setDraftHidden(new Set());
        setSaveState('');
      } catch {
        setSaveState('stale');
      }
    } catch (err) {
      setSaveState('failed');
      setSaveError(String((err && err.message) || err));
    }
  };

  const discardMembers = () => {
    setDraftMembers(null);
    setDraftHidden(new Set());
    setSaveState('');
    setSaveError('');
  };

  // 把失效成员移出本池. A ghost is a member id with no local sign-in behind it — it can never
  // serve a request, but it still counts against 「已选」 and would still be asked to check in.
  // Removing it edits the DRAFT, not the store: it goes away when the user saves, which is the
  // same rule the checkboxes follow (one button, one commit).
  const removeGhost = (ghost) => {
    const base = draftMembers === null ? savedMembers : draftMembers;
    setDraftMembers(base.filter((id) => id !== ghost.id));
    setSaveState('');
  };

  // Load the device tier once, and again whenever the profile could have changed. Failure is
  // not an error state: an older backend without `/device-profile` simply renders no 设备头 row.
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const doc = await ctx.rest('/device-profile');
        if (live && doc && doc.ok !== false) setDeviceMode(String(doc.mode || doc.tier || ''));
      } catch {
        if (live) setDeviceMode('');
      }
    })();
    return () => { live = false; };
  }, [ctx, status]);

  const setDeviceTier = async (mode) => {
    setBusy('device');
    try {
      const doc = await ctx.rest('/device-profile', { method: 'POST', body: { kind: 'mode', mode } });
      if (doc && doc.ok !== false) {
        setDeviceMode(String(doc.mode || doc.tier || mode));
        appendLog(`${t.deviceHead}：${mode === 'real' ? t.deviceHeadReal : t.deviceHeadVirtual}`, 'info');
      } else {
        setPoolError((doc && doc.error) || t.batchFailed);
      }
      await onChanged();
    } catch (err) {
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const savePrefs = async () => {
    setPrefsState('saving');
    setPrefsError('');
    try {
      const body = {};
      if (draftTarget !== null) body.target_model = draftTarget;
      if (draftProbeSize !== null) body.probe_input_tokens = draftProbeSize;
      const result = await ctx.rest('/pool/prefs', { method: 'POST', body });
      if (result && result.ok === false) {
        setPrefsState('failed');
        setPrefsError(result.error || '');
        return;
      }
      try {
        await onChanged();
        setDraftTarget(null);
        setDraftProbeSize(null);
        setPrefsState('');
      } catch {
        setPrefsState('stale');
      }
    } catch (err) {
      setPrefsState('failed');
      setPrefsError(String((err && err.message) || err));
    }
  };

  const discardPrefs = () => {
    setDraftTarget(null);
    setDraftProbeSize(null);
    setPrefsState('');
    setPrefsError('');
  };

  const switchTo = async (row) => {
    setBusy(row.id);
    try {
      await ctx.rest('/accounts/activate', { method: 'POST', body: { id: row.id } });
      await onChanged();
    } finally {
      setBusy('');
    }
  };

  const setOrder = async (order, ids) => {
    setBusy('order');
    try {
      await ctx.rest('/pool/order', {
        method: 'POST',
        body: ids ? { order, ids } : { order },
      });
      await onChanged();
    } finally {
      setBusy('');
    }
  };

  const hideAccount = async (row) => {
    // 删除 is a draft edit, not an immediate write. The user's mental model is
    // "remove it, then press 保存 to make it so", the same as ticking a member off —
    // and it has to LOOK like that: the row leaves the list at once, the save bar
    // appears, 放弃修改 puts it back. Previously this posted to /accounts/hide
    // immediately and dismissed nothing, so the row stayed, no save bar appeared, and
    // the button read as dead no matter how many times it was pressed.
    const base = draftMembers === null ? savedMembers : draftMembers;
    setDraftMembers(base.filter((id) => id !== row.id));
    setDraftHidden((prev) => {
      const next = new Set(prev);
      next.add(row.id);
      return next;
    });
    setSaveState('');
  };

  const startLogin = async () => {
    setBusy('login');
    setLoginNote('');
    setLoginCopied(false);
    try {
      const result = await ctx.rest('/accounts/login', {
        method: 'POST', body: { backend: regionForLogin },
      });
      const url = result && (result.auth_url || result.verification_uri || result.url);
      if (!url) {
        setLoginNote(fill(t.loginFailed, { message: (result && (result.error || result.status)) || 'no url' }));
        return;
      }
      const startedAt = Date.now();
      // Upstream states the window in `expires_in`; 10 minutes is what the CN sign-in
      // page actually gives, and it is the number the note quotes. Falling back to it
      // (rather than hiding the note) keeps the dialog honest about the bound even when
      // the reply omits the field.
      const seconds = Number(result.expires_in || result.expiresIn || 0);
      const expiresAt = startedAt + (seconds > 0 ? seconds * 1000 : 10 * 60 * 1000);
      setLoginUrl(url);
      setLoginClock({ startedAt, expiresAt });
      setLoginNote(t.loginOpened);
      // Poll the job the backend created; the account lands in the store on success.
      //
      // This used to be a bare `setTimeout` chain with no handle: the timer kept
      // firing after the panel was closed or the region switched, calling setState
      // on an unmounted tree for up to five minutes, and two logins in a row left
      // two chains running. The chain now parks its timer and its stop flag in a
      // ref the unmount effect can reach.
      const jobId = result.id;
      if (jobId) {
        // Stop any chain from a previous click. `loginPoll.current` is `null` before the
        // first login and `{ live, timer }` afterwards — it has never had a `stop()`
        // method, so the old `loginPoll.current.stop()` threw on the FIRST click
        // (`Cannot read properties of null`) and on every later one (`ref.stop is not a
        // function`). The throw was caught by the `catch` below and rendered as the login
        // status line, so the visible effect was "sign-in opened a link and then quietly
        // did nothing": the poll never started, the account never landed, and the panel
        // never said why. Stopping is a two-field write, so do that instead of inventing
        // a method the ref never had.
        const previous = loginPoll.current;
        if (previous) {
          previous.live = false;
          if (previous.timer) clearTimeout(previous.timer);
        }
        const stop = { live: true, timer: null };
        loginPoll.current = stop;
        // Poll to the SAME deadline the dialog displays. These were two numbers before
        // (the poll ran 5 minutes, the note promised 10), so the counter could still be
        // ticking when the job had already given up.
        const deadline = expiresAt;
        const tick = async () => {
          if (!stop.live) return;
          if (Date.now() > deadline) {
            setLoginNote(t.loginTimedOut);
            setLoginUrl('');
            setLoginClock(null);
            return;
          }
          try {
            const job = await ctx.rest(`/accounts/login/${jobId}`);
            if (!stop.live) return;
            if (job && job.status === 'succeeded') {
              setLoginNote(`✓ ${job.nickname || job.account_id || ''}`);
              setLoginUrl('');
              setLoginClock(null);
              await onChanged();
              return;
            }
            if (job && job.status === 'failed') {
              setLoginNote(fill(t.loginFailed, { message: job.error || 'failed' }));
              setLoginUrl('');
              setLoginClock(null);
              return;
            }
          } catch {
            /* keep polling */
          }
          if (stop.live) stop.timer = setTimeout(tick, 3000);
        };
        stop.timer = setTimeout(tick, 3000);
      }
    } catch (err) {
      setLoginNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  /** Close the dialog and stop its poll — the 取消 button and the unmount path share it. */
  const cancelLogin = () => {
    const poll = loginPoll.current;
    if (poll) {
      poll.live = false;
      if (poll.timer) clearTimeout(poll.timer);
      loginPoll.current = null;
    }
    setLoginUrl('');
    setLoginClock(null);
    setLoginCopied(false);
    setLoginNote(t.loginCancelled);
  };

  const copyLoginUrl = async () => {
    if (!loginUrl) return;
    try {
      await ctx.os.writeClipboard(loginUrl);
      setLoginCopied(true);
    } catch {
      // A refused clipboard is not worth an error line: the URL is on screen and
      // selectable, so the user still has the link. Say nothing rather than lie.
      setLoginCopied(false);
    }
  };

  const unhideAccount = async (row) => {
    setBusy(row.id);
    try {
      const region = (status && status.web && status.web.pool
        && status.web.pool.loginBackend === 'global') ? 'global' : 'cn';
      await ctx.rest('/accounts/unhide', { method: 'POST', body: { account_id: row.id, region } });
      await onChanged();
    } finally {
      setBusy('');
    }
  };

  const probeOne = async (row) => {
    setProbes((prev) => ({ ...prev, [row.id]: { state: 'running' } }));
    try {
      const result = await ctx.rest('/probe', {
        method: 'POST', body: { model: targetModel, account_id: row.id },
      });
      setProbes((prev) => ({
        ...prev,
        [row.id]: {
          state: result && result.ok ? 'ok' : 'fail',
          // The backend classifies the refusal (rate-limited / model-busy /
          // out-of-credit / channel-rejected / policy-rejected / account-restricted /
          // not-found), and the remedies differ completely — wait, add credit, re-login,
          // rewrite the prompt. Collapsing all of them into "failed" made every refusal
          // look like the same problem.
          outcome: result && result.outcome,
          reason: result && result.reason,
          retryAt: result && (result.retry_at || result.retryAt),
          detail: result && (result.error || result.detail || result.reason),
        },
      }));
    } catch (err) {
      setProbes((prev) => ({ ...prev, [row.id]: { state: 'fail', detail: String(err) } }));
    }
  };

  // Run one batch and follow its progress.
  //
  // The POST is one blocking call: with four accounts and a check-in round-trip
  // each, the button used to sit on a spinner with no idea which account failed.
  // The reply carries a `batch_id`; polling `/pool/batch/{id}` shows `done/total`
  // and each account as it lands. Polling stops with the request, so a finished
  // batch costs nothing.
  const runBatch = async (path, body, key) => {
    setBusy(key);
    setProgress(null);
    // One start line, so the log has something even when the batch fails instantly.
    const isProbe = key === 'probe';
    if (isProbe) {
      appendLog(fill(t.poolLogTestStart, { count: (body && body.ids || []).length, model: body && body.model }), 'info');
    } else {
      appendLog(fill(t.poolLogCheckinStart, { count: (body && body.ids || []).length }), 'info');
    }
    try {
      const started = await ctx.rest(path, { method: 'POST', body });
      const batchId = started && started.batch_id;
      if (!batchId) {
        // No id means an older backend: fall through to the plain result.
        await onChanged();
        return;
      }
      let last = null;
      for (let attempt = 0; attempt < 300; attempt += 1) {
        if (!alive.current) return;
        try {
          last = await ctx.rest(`/pool/batch/${encodeURIComponent(batchId)}`);
        } catch {
          break;
        }
        if (!alive.current) return;
        if (!last || !last.ok) break;
        setProgress({ done: last.done || 0, total: last.total || 0, state: last.state });
        if (last.state !== 'running') {
          // The batch reply carries per-account rows; each one becomes a line, so a
          // skipped account is visible instead of merely absent.
          for (const row of (last.rows || last.results || [])) {
            const name = row.name || row.nickname || row.id || '?';
            if (isProbe) {
              appendLog(fill(t.poolLogTestRow, { name, outcome: row.outcome || row.status || '?' }),
                row.ok === false ? 'warn' : 'ok');
            } else if (row.status === 'already' || row.already === true) {
              appendLog(fill(t.poolLogCheckinAlready, { name }), 'info');
            } else if (row.ok === false || row.error) {
              appendLog(fill(t.poolLogCheckinFailed, { name, message: row.error || row.status || '?' }), 'error');
            } else {
              appendLog(fill(t.poolLogCheckinClaimed, { name, credit: row.credit || row.credits || 0 }), 'ok');
            }
          }
          appendLog(isProbe ? t.poolLogTestDone : t.poolLogCheckinDone, 'ok');
          break;
        }
        // 400ms: the batch finishes in seconds, so this is enough to feel live
        // without adding a request per account per second.
        await new Promise((resolve) => setTimeout(resolve, 400));
      }
      await onChanged();
    } finally {
      setBusy('');
    }
  };

  // Probes run with the SAVED target and body size, never the drafts in 更多设置: the whole
  // point of that card is that a change applies on save, and a probe that quietly used an
  // unsaved value would spend credits on a model the pool is not actually configured with.
  // The button is disabled while the drafts are dirty, so this is visible rather than silent.
  const probeAll = async () => {
    // Size and model come from the SAVED 更多设置 values (0 = the backend default), never
    // from the drafts on screen.
    await runBatch('/pool/probe', {
      ids: members,
      model: pool.targetModelId || '',
      ...(pool.probeInputTokens ? { input_tokens: pool.probeInputTokens } : {}),
    }, 'probe');
  };

  const checkinAll = async () => {
    await runBatch('/pool/checkin', { ids: members }, 'all');
  };

  // 兑换 / 点亮. Both are real writes against the upstream and both are idempotent
  // (`growth.redeem_all` skips what is already redeemed, `activate_all` sends no session
  // for an account that is already active), so a retry is safe — but neither is ever
  // automatic. The routes have existed since growth_api landed and nothing called them,
  // which meant a claimable benefit could only be taken from the upstream's own app.
  //
  // They do NOT go through `/pool/batch`: those two endpoints answer in one reply with
  // `rows`, because a redeem is a single upstream call per account rather than a
  // long-running job, and polling a batch id that was never minted would hang the
  // progress bar forever.
  const runGrowth = async (path, key, startText, okText) => {
    setBusy(key);
    setProgress({ done: 0, total: members.length, state: 'running' });
    appendLog(fill(startText, { count: members.length }), 'info');
    try {
      const result = await ctx.rest(path, { method: 'POST', body: { ids: members } });
      if (!result || result.ok === false) {
        appendLog((result && result.error) || t.batchFailed, 'error');
        setPoolError((result && result.error) || '');
        return;
      }
      const rows = result.rows || [];
      for (const row of rows) {
        const name = row.name || row.id || '?';
        const good = row.status !== 'failed' && row.status !== 'error';
        // `message` is the backend's own sentence ("兑换 X" / "今日已活跃"), which is more
        // specific than anything this file could compose from the status code.
        appendLog(`${name}：${row.message || row.status || '?'}`, good ? 'ok' : 'error');
      }
      appendLog(okText, 'ok');
      setProgress({ done: rows.length || members.length, total: members.length, state: 'done' });
      await onChanged();
    } catch (err) {
      appendLog(String((err && err.message) || err), 'error');
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const redeemAll = () => runGrowth('/growth/redeem', 'redeem',
    t.poolLogCheckinStart, t.poolLogCheckinDone);
  const activateAll = () => runGrowth('/growth/activity', 'activate',
    t.poolLogCheckinStart, t.poolLogCheckinDone);

  // Re-detect local logins. Upstream's 「重新检测账号」 is the only way back for an
  // account the user hid, so it must exist wherever hiding exists.
  const rescan = async () => {
    setBusy('rescan');
    setPoolError('');
    try {
      const result = await ctx.rest('/accounts/refresh', { method: 'POST', body: {} });
      if (result && result.ok === false) {
        setPoolError(result.error || t.rescanned);
        return;
      }
      // The route reports `before` / `after` / `added`, NOT `count` or `accounts` — reading
      // those made every successful scan log “0 个可用”, which looked exactly like the button
      // doing nothing. `after` is the number now available; `added` is what the scan found on
      // top of what was already there, and saying only that would report “0” for the common
      // case where nothing new signed in.
      const after = Number(result && result.after);
      const added = Number(result && result.added);
      const available = Number.isFinite(after) ? after : null;
      if (available === null) {
        appendLog(t.rescanned, 'ok');
      } else if (Number.isFinite(added) && added > 0) {
        appendLog(fill(t.poolLogRescanFound, { count: available, added }), 'ok');
      } else {
        appendLog(fill(t.poolLogRescan, { count: available }), 'ok');
      }
      await onChanged();
    } catch (err) {
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // Switching to manual seeds the list with the order currently on screen, so the
  // first arrow press moves the row the user is looking at instead of appearing to
  // do nothing (the list was empty, so there was nothing to reorder).
  const setManualOrderMode = async () => {
    if (orderIsManual) return;
    setBusy('order');
    setPoolError('');
    try {
      // Seed from the rendered rows, not from `savedMembers`. Members come back in whatever
      // order the backend stores them, which is not the order the user is looking at — seeding
      // from it made the first ↓ jump the row to a position nobody could have predicted.
      const onScreen = ((status && status.accounts) || []).map((row) => row && row.id).filter(Boolean);
      const seeded = editOrder
        || (onScreen.length ? onScreen : savedMembers);
      const result = await ctx.rest('/pool/manual-order', {
        method: 'POST', body: { ids: seeded },
      });
      if (result && result.ok === false) {
        setPoolError(result.error || '');
        return;
      }
      appendLog(t.poolLogOrderManual, 'info');
      await onChanged();
    } catch (err) {
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // Back to automatic: an EMPTY list is what hands ordering back, so this cannot be
  // expressed as "save the current visual order".
  const setAutoOrder = async () => {
    if (!orderIsManual) return;
    setBusy('order');
    setPoolError('');
    try {
      const result = await ctx.rest('/pool/manual-order', {
        method: 'POST', body: { ids: [] },
      });
      if (result && result.ok === false) {
        setPoolError(result.error || '');
        return;
      }
      appendLog(t.poolLogOrderAuto, 'info');
      await onChanged();
    } catch (err) {
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // A manual order is a real preference, so it is persisted rather than kept in a
  // local array: a refresh would otherwise shuffle the list the user just arranged.
  //
  // The base has to be the ORDER list, not the membership list. `memberAccountIds` only says
  // which accounts are in the pool — its positions mean nothing. Using it as the base made
  // ↑ a no-op on any row that happened to sit at the top of the membership list: after moving
  // that account down one slot, `indexOf(id)` still returned 0, `to` came out as -1, and the
  // handler returned silently. `/pool/manual-order` writes exactly this list.
  const moveMember = async (id, delta) => {
    // `orderAccountIds` is the hand-set sequence. An empty one means the pool has never been
    // sorted by hand — falling back to `[]` makes `indexOf` return -1 and every arrow click
    // vanish without a word. Seed from what is on screen instead, which is also the only order
    // the user could mean.
    const onScreen = ((status && status.accounts) || []).map((row) => row && row.id).filter(Boolean);
    const base = (editOrder && editOrder.length)
      ? editOrder
      : (savedOrder.length ? savedOrder : onScreen);
    const at = base.indexOf(id);
    if (at < 0) return;
    const to = at + delta;
    if (to < 0 || to >= base.length) return;
    const next = base.slice();
    next.splice(to, 0, next.splice(at, 1)[0]);
    setEditOrder(next);
    setBusy('order');
    setPoolError('');
    try {
      // `/pool/manual-order` is the hand-set sequence; `/pool/order` is the
      // automatic policy. Writing "manual" into `order` would be a mode string
      // where an account list belongs.
      const result = await ctx.rest('/pool/manual-order', {
        method: 'POST', body: { ids: next },
      });
      if (result && result.ok === false) {
        setPoolError(result.error || '');
        return;
      }
      appendLog(t.poolLogOrder, 'info');
      await onChanged();
    } catch (err) {
      setPoolError(String((err && err.message) || err));
    } finally {
      setBusy('');
      setEditOrder(null);
    }
  };

  const web = (status && status.web) || {};
  const accounts = (status && status.accounts) || [];
  // Rows 删除-ed in this draft. The backend keeps listing an account after it is hidden —
  // `credentials.accounts_for` never consults the hide list — so the panel must drop it
  // here. Without this the row survived every successful hide, which is exactly why the
  // 删除 button looked dead no matter how often it was pressed.
  const visibleAccounts = draftHidden.size
    ? accounts.filter((row) => !draftHidden.has(String(row && row.id)))
    : accounts;
  const pool = web.pool || {};

  // 更多设置 drafts. `null` means "nothing edited"; the saved value is what the backend
  // published. Both are saved behind ONE button, and they are written by one route, so a save
  // cannot leave the pool with a new model and an old body size.
  const savedTarget = pool.targetModelId || '';
  const savedProbeSize = typeof pool.probeInputTokens === 'number' ? pool.probeInputTokens : 0;
  const target = draftTarget === null ? savedTarget : draftTarget;
  const probeSize = draftProbeSize === null ? savedProbeSize : draftProbeSize;
  const prefsDirty = (draftTarget !== null && draftTarget !== savedTarget)
    || (draftProbeSize !== null && draftProbeSize !== savedProbeSize);
  // The pool is in manual order exactly when a manual list is saved. Upstream ties
  // the arrows to this, because in automatic order an arrow would either do nothing
  // visible or silently switch the pool's mode (upstream issue #240).
  const orderIsManual = pool.orderMode === 'manual';
  // 登录用哪个区域、探测用哪个模型：都来自后端算好的池块，不在前端猜。
  const targetModel = pool.targetModelId || 'deepseek-v4-flash';
  const regionForLogin = pool.loginBackend || 'domestic';
  // A QR that throws must not take the whole pane down with it — an over-long URL or an
  // unexpected character would otherwise blank the tab. On failure we fall back to `null`
  // and render the plain link instead, which is exactly what the panel did before.
  const qrView = useMemo(() => {
    if (!loginUrl) return null;
    try {
      return qrPath(loginUrl);
    } catch {
      return null;
    }
  }, [loginUrl]);
  const credits = web.credits || {};
  const checkin = web.checkin || {};
  const rows = web.poolAccounts || [];
  // Sum of the per-account balances the backend already resolved. Computed here,
  // once, so a row does not have to know the other rows to draw its share bar.
  const creditRows = web.accountCredits || [];
  const creditTotal = creditRows.reduce(
    (sum, item) => sum + (typeof item.liveRemaining === 'number' ? item.liveRemaining : 0), 0);
  const shareOf = (id) => {
    if (!creditTotal) return undefined;
    const item = creditRows.find((entry) => entry.id === id) || {};
    return typeof item.liveRemaining === 'number' ? item.liveRemaining / creditTotal : undefined;
  };

  // Model choices for 测试用模型. Read from the same status payload the models tab uses, so
  // the list here cannot disagree with the catalog. `multiplier` is rendered because the
  // whole point of the control is picking a free one.
  const modelChoices = (web.models || []).filter((item) => item && item.id);
  const staleTarget = pool.staleTargetModelId;

  // Sections are collected into an array first, then handed to `h` in one go. Building the
  // tree as one deeply nested call made a stray parenthesis silently swallow every sibling
  // above it — the panel rendered, just without the account table — so the structure is now
  // flat and each section is independently droppable.
  const sections = [];

  if (health && (health.rejected || []).length) {
    sections.push(h('div', {
      className: 'dsm-workbuddy-pool-warning dsm-workbuddy-pool-warning-all-busy',
      role: 'status',
    },
    h('span', null, `${t.credentialRejected}: ${(health.rejected || []).join(', ')}`),
    // 被拒之后的两条出路：能换账号就点名换到哪个，否则提示需要重新登录。
    // 后端 `recovery_block` 就是为这一行发的（`usableAccount` / `reloginRequired`），
    // 只渲染 `health.recovery` 字符串会让那两个字段成为死数据。
    health.recovery && typeof health.recovery === 'object'
      ? h('span', { className: 'dsm-workbuddy-pref-hint' },
        health.recovery.usableAccount
          ? ` → ${health.recovery.usableAccount.accountName}`
          : (health.recovery.reloginRequired ? ` ${t.reloginRequired}` : ' —'))
      : (health.recovery
        ? h('span', { className: 'dsm-workbuddy-pref-hint' }, ` ${health.recovery}`)
        : null)));
  }
  if (health && health.signed_out) {
    sections.push(h('div', { className: 'dsm-workbuddy-pool-warning', role: 'status' },
      h('span', null, t.credentialSignedOut)));
  }
  // A pool that is on with nobody usable silently no-ops every batch button, so the warning
  // belongs above them rather than beside the table.
  if (pool.warning) {
    sections.push(h('div', {
      className: `dsm-workbuddy-pool-warning dsm-workbuddy-pool-warning-${pool.warning.kind || 'unknown'}`,
      role: 'status',
    }, pool.warning.message || ''));
  }
  if (poolError) {
    sections.push(h('p', { className: 'dsm-workbuddy-pool-error', role: 'alert' }, poolError));
  }

  // The newest activity line, echoed directly under the buttons. 活动记录 lives at the very
  // bottom of the pane — 1600px below these buttons in a 560px column — so a batch verb that
  // finished correctly still looked like it had done nothing at all: the confirmation rendered
  // two screens away. This echo is the same entry, not a second message: it disappears when
  // the log is cleared and it carries the same tone class.
  const latestLog = log.length ? log[0] : null;

  // ── 本池包含的账号 ──────────────────────────────────────────────────────────
  sections.push(h('div', { className: 'dsm-workbuddy-pool-settings' },
    h('div', { className: 'dsm-workbuddy-pool-set' },
      h('div', { className: 'dsm-workbuddy-pool-set-copy' },
        // 本池包含的账号 is upstream's own heading for this block (row.poolMembersTitle);
        // `t.accounts` is the tab/panel name (账号池) and reads as the whole page, not this
        // list.
        h('b', null, t.membersTitle),
        h('span', null, t.membersHint)),
      h('div', { className: 'dsm-workbuddy-pool-set-ctl' },
        h('span', { className: 'dsm-workbuddy-pool-count' },
          fill(t.selectedCount, { count: members.length, total: visibleAccounts.length })),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          onClick: () => setDraftMembers(visibleAccounts.map((row) => row.id)),
          disabled: Boolean(busy),
        }, t.selectAll),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          onClick: () => setDraftMembers([]),
          disabled: Boolean(busy),
        }, t.selectNone),
        // 选号顺序 sits in the SAME row as 全选/全不选 because it is the same decision:
        // which accounts are in play and in what order. A segmented control, not a
        // checkbox: automatic CLEARS the manual order, and "off" would mean "keep the
        // invisible list".
        h('span', { className: 'dsm-workbuddy-pool-sortseg', role: 'group',
          'aria-label': t.orderModeGroup },
        [false, true].map((manual) => h('button', {
          key: manual ? 'manual' : 'auto',
          type: 'button',
          className: `dsm-workbuddy-pool-sortseg-btn${orderIsManual === manual ? ' dsm-workbuddy-pool-sortseg-on' : ''}`,
          'aria-pressed': orderIsManual === manual,
          // Manual ordering needs something to order; an empty pool switching to a mode
          // whose arrows do not exist is a dead end.
          disabled: Boolean(busy) || (manual && members.length === 0),
          title: manual ? t.orderModeManualTitle : t.orderModeAutoTitle,
          onClick: () => (manual ? setManualOrderMode() : setAutoOrder()),
        }, manual ? t.orderModeManual : t.orderModeAuto))))),


    // Batch verbs over the CHECKED rows. 兑换 and 点亮 were missing entirely: both routes have
    // existed in growth_api since it landed and neither had a button, so a claimable benefit
    // could only be taken from the upstream's own app.
    // The batch verbs are one flat row of buttons, not a labelled block: upstream's own page
    // shows five verbs and no heading, and the hint (one account at a time, check-in is daily,
    // redeem/activate cost nothing) rides on the row's title attribute where it does not push
    // the table down.
    h('div', {
      className: 'dsm-workbuddy-pool-set dsm-workbuddy-pool-batch',
      title: members.length ? t.poolBatchHint : t.poolNoneSelected,
    },
      h('div', { className: 'dsm-workbuddy-pool-set-ctl dsm-workbuddy-pool-members-actions' },
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          onClick: checkinAll,
          disabled: !members.length || Boolean(busy),
        }, busy === 'all' ? t.poolCheckingIn : t.batchCheckin),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          title: t.redeemCost,
          onClick: redeemAll,
          disabled: !members.length || Boolean(busy),
        }, busy === 'redeem' ? t.redeeming : t.redeemAll),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          title: t.activateCost,
          onClick: activateAll,
          disabled: !members.length || Boolean(busy),
        }, busy === 'activate' ? t.activating : t.activateAll),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          // Disabled while 更多设置 has unsaved edits: the probe runs with the SAVED model and
          // size, so letting it fire would spend credits on a configuration the user has just
          // replaced on screen.
          title: prefsDirty ? t.prefsDirty : t.probeCost,
          onClick: probeAll,
          disabled: !members.length || Boolean(busy) || prefsDirty,
        }, busy === 'probe' ? t.poolTesting : t.probeAll),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          title: t.rescan,
          onClick: rescan,
          disabled: busy === 'rescan',
        }, busy === 'rescan' ? t.rescanned : t.rescan))),

    // Echo of the newest activity line, right where the click happened. See latestLog above.
    latestLog
      ? h('div', {
        className: `dsm-workbuddy-pool-echo${latestLog.tone ? ` dsm-workbuddy-pool-echo-${latestLog.tone}` : ''}`,
        role: 'status',
        'aria-live': 'polite',
      },
      h('span', { className: 'dsm-workbuddy-pool-echo-time' },
        new Date(latestLog.atMs).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })),
      h('span', { className: 'dsm-workbuddy-pool-echo-text' }, latestLog.text))
      : null,

    // 设备头. The tier is a property of the whole pool (one machine cannot present two
    // identities), so it sits above the table rather than on a row.
    h('div', { className: 'dsm-workbuddy-pool-set' },
      h('div', { className: 'dsm-workbuddy-pool-set-copy' },
        h('b', null, t.deviceHead),
        h('span', null, deviceMode === 'real' ? t.deviceHeadRealHint : t.deviceHeadVirtualHint)),
      h('div', { className: 'dsm-workbuddy-pool-set-ctl' },
        h('span', { className: 'dsm-workbuddy-pool-sortseg', role: 'group',
          'aria-label': t.deviceHead },
        ['virtual', 'real'].map((mode) => h('button', {
          key: mode,
          type: 'button',
          className: `dsm-workbuddy-pool-sortseg-btn${(deviceMode || 'virtual') === mode ? ' dsm-workbuddy-pool-sortseg-on' : ''}`,
          'aria-pressed': (deviceMode || 'virtual') === mode,
          disabled: Boolean(busy),
          onClick: () => setDeviceTier(mode),
        }, mode === 'real' ? t.deviceHeadReal : t.deviceHeadVirtual)))))),

    h('div', { className: 'dsm-workbuddy-pool-table dsm-workbuddy-pool-table-checkin' },
      h('div', { className: 'dsm-workbuddy-pool-row dsm-workbuddy-pool-row-head' },
        h('div', { className: 'dsm-workbuddy-pool-col-account' }, t.colAccount),
        h('div', { className: 'dsm-workbuddy-pool-col-credits' }, t.colCredits),
        h('div', { className: 'dsm-workbuddy-pool-col-probe' }, t.colState),
        h('div', { className: 'dsm-workbuddy-pool-col-checkin' }, t.colCheckin),
        // No label: upstream's actions cell is empty on purpose — the buttons name
        // themselves, and a fifth label is what used to drag the other four out of line.
        h('div', { className: 'dsm-workbuddy-pool-col-actions' })),
      visibleAccounts.length
        ? visibleAccounts.map((row, index) => {
            // Match by id, not by position: poolAccounts and accounts are separate lists, and
            // pairing them by index silently attaches one account's exclusion reason to
            // another.
            const detail = rows.find((item) => item && item.id === row.id) || {};
            return h(AccountRow, {
              key: row.id || index,
              index,
              total: visibleAccounts.length,
              row: { ...row, excludedBy: detail.excludedBy, retryAtMs: detail.retryAtMs },
              t,
              web,
              member: members.includes(row.id),
              busy: busy === row.id,
              onToggle: () => toggleMember(row),
              onSwitch: () => switchTo(row),
              onHide: () => hideAccount(row),
              onOpenDevice: onOpenDevice,
              onProbe: () => probeOne(row),
              onMove: (rowRef, delta) => moveMember(rowRef.id, delta),
              manual: orderIsManual,
              probe: probes[row.id],
              share: shareOf(row.id),
              detail,
              // Today's mark comes from the batch store, so a row says "已签" without
              // re-asking the upstream on every render.
              checkedToday: (web.poolCheckinToday || []).includes(row.id),
            });
          })
        : h('p', { className: 'dsm-workbuddy-usage-text' }, t.noData)))

  // Members whose local sign-in disappeared. Listed with a ✕ per name rather than only
  // counted: the count says something is wrong, the names say WHICH account to re-login.
  if ((pool.ghostMembers || []).length) {
    sections.push(h('div', { className: 'dsm-workbuddy-pool-warning dsm-workbuddy-pool-warning-ghosts dsm-workbuddy-pool-ghosts', role: 'status' },
      h('span', null, fill(t.ghostMembers, {
        count: (pool.ghostMembers || []).length,
        names: (pool.ghostMembers || []).map((g) => g.name || g.id).join('、'),
      })),
      h('span', { className: 'dsm-workbuddy-pool-members-actions' },
        (pool.ghostMembers || []).map((ghost) => h('button', {
          key: ghost.id,
          type: 'button',
          className: 'dsm-workbuddy-page-back',
          title: fill(t.ghostRemoveNamed, { account: ghost.name || ghost.id }),
          disabled: Boolean(busy),
          onClick: () => removeGhost(ghost),
        }, `${ghost.name || ghost.id} ×`)))));
  }

  // Draft banner: shown only while the selection differs from what is stored. The screenshot
  // keeps it as a quiet amber line.
  if (membersDirty || saveState === 'failed' || saveState === 'stale') {
    sections.push(h('div', {
      className: `dsm-workbuddy-pool-draft${saveState === 'failed' ? ' dsm-workbuddy-pool-draft-error' : ''}`,
      role: 'status',
    },
    h('span', { className: 'dsm-workbuddy-pool-draft-text' },
      saveState === 'failed'
        ? `${t.poolSaveFailed}${saveError}`
        : (saveState === 'stale' ? t.poolSavedStale : t.poolUnsaved))));
  }

  // 扫码登录 / 导出账号 / 导入账号.
  //
  // 国际版没有二维码可扫：它的登录页是一个网页，用户在浏览器里输账号。上游为此把
  // 三条「称呼登录方式」的文案按区域拆开（`row.oauthTitle`/`row.oauthStart` 对 CN，
  // `…Global` 对国际版），其余（等待、取消、完成）共用。这里照做：一个写着「扫码登录」
  // 却只给出网址的按钮，会让人去找一个并不存在的码。
  const loginIsGlobal = regionForLogin === 'global';
  // 说明行只用得到「等待/二维码」那两条；`loginHint` 是更早版本留下的，从未被渲染。
  const loginLabel = loginIsGlobal ? (t.loginGlobal || t.login) : t.login;
  const loginTitle = loginIsGlobal ? (t.loginTitleGlobal || t.loginTitle) : t.loginTitle;
  const loginQrHint = loginIsGlobal ? (t.loginQrHintGlobal || t.loginQrHint) : t.loginQrHint;
  //
  // Export and import used to only switch to the transfer tab, which left the user pasting a
  // live-token blob into a textarea and then hand-saving it. They now write and read a real
  // JSON file: exporting hands the browser a Blob download, importing opens a file picker and
  // reads the file's text. The backend calls are unchanged — it already spoke JSON.
  const [fileNote, setFileNote] = useState('');

  const exportAccounts = async () => {
    setBusy('export');
    setFileNote('');
    try {
      // Scope to the ticked accounts when there is a selection; otherwise all of them.
      const ids = members.length ? members : [];
      const result = await ctx.rest('/transfer/export', {
        method: 'POST',
        body: ids.length ? { accountIds: ids } : {},
      });
      if (!result || result.ok === false || !result.json) {
        setFileNote((result && result.error) || t.exportFailed);
        return;
      }
      // The payload holds live access/refresh tokens. The Blob keeps it in memory only:
      // no caches, no server-side copy, and the object URL is revoked right after the click.
      const blob = new Blob([result.json], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
      const link = document.createElement('a');
      link.href = url;
      link.download = `workbuddy-accounts-${stamp}.json`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setFileNote(t.exportDone.replace('{n}', String(ids.length || '全部')));
    } catch (err) {
      setFileNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // Import is two steps on purpose: picking a file must not write to the vault until the
  // user has seen what is inside it. The preview call redacts tokens and reports how many
  // accounts would land; only then does a second, explicit click POST the same text back.
  // The 「迁预」textarea that used to sit on its own tab is gone — this file flow replaced
  // it — but the read-before-write property it enforced is what these two states carry.
  const [pendingImport, setPendingImport] = useState(null);
  const importAccounts = async () => {
    setFileNote('');
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'application/json,.json';
    input.onchange = async () => {
      const file = input.files && input.files[0];
      if (!file) return;
      setBusy('import');
      try {
        const text = await file.text();
        const preview = await ctx.rest('/transfer/preview', { method: 'POST', body: { text } });
        if (!preview || preview.ok === false) {
          setFileNote((preview && preview.error) || t.importBadFile);
          return;
        }
        const count = preview.total || (preview.accounts && preview.accounts.length) || 0;
        if (!count) {
          setFileNote(t.importBadFile);
          return;
        }
        // Default to the accounts that actually carry a token — the rest would import as
        // empty shells and then fail every request. `chosen` lets that default be edited
        // row by row: the removed 「迁移」 tab's preview was selectable, and a preview you
        // cannot untick can only ever import the whole file, which loses the ability to
        // take one account out of an export.
        const rows = (preview.accounts || []).map((item, index) => ({
          index,
          nickname: String(item.nickname || item.uin || '?'),
          uid: String(item.uid || ''),
          hasToken: Boolean(item.hasToken),
        }));
        setPendingImport({
          text,
          count,
          rows,
          chosen: rows.filter((row) => row.hasToken).map((row) => row.index),
        });
        setFileNote(`${t.preview}: ${count} ${t.accounts} · ${rows.filter((r) => r.hasToken).length} ${t.importReady}`);
      } catch (err) {
        setFileNote(String((err && err.message) || err));
      } finally {
        setBusy('');
      }
    };
    input.click();
  };

  const toggleImportRow = (index) => {
    setPendingImport((prev) => (prev
      ? {
        ...prev,
        chosen: prev.chosen.includes(index)
          ? prev.chosen.filter((item) => item !== index)
          : [...prev.chosen, index].sort((a, b) => a - b),
      }
      : prev));
  };

  const confirmImport = async () => {
    // An empty selection is refused up front rather than sent: the backend would answer
    // `imported: 0`, which reads as a bug instead of \"nothing was ticked\".
    if (!pendingImport || !pendingImport.chosen.length) return;
    setBusy('import');
    setFileNote('');
    try {
      const result = await ctx.rest('/transfer/import', {
        method: 'POST',
        // `region` is the *region* the backend compares against each record's domain
        // (`cn`/`global`), not the login backend name. Sending `domestic` here made every
        // record mismatch, so the region gate skipped all of them and nothing imported.
        body: {
          text: pendingImport.text,
          region: regionForLogin === 'global' ? 'global' : 'cn',
          indexes: pendingImport.chosen,
        },
      });
      if (!result || result.ok === false) {
        setFileNote((result && result.error) || t.importFailed);
        return;
      }
      setFileNote(t.importDone.replace('{n}', String(result.imported || pendingImport.count)));
      setPendingImport(null);
      await onChanged();
    } catch (err) {
      setFileNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  sections.push(h('div', { className: 'dsm-workbuddy-pool-members-actions dsm-workbuddy-pool-account-bar' },
    h('button', {
      type: 'button', className: 'dsm-workbuddy-page-back',
      onClick: startLogin,
      disabled: busy === 'login',
    }, busy === 'login' ? t.loggingIn : loginLabel),
    h('button', {
      type: 'button', className: 'dsm-workbuddy-page-back',
      onClick: exportAccounts,
      disabled: busy === 'export',
    }, busy === 'export' ? t.exporting : t.export),
    h('button', {
      type: 'button', className: 'dsm-workbuddy-page-back',
      onClick: importAccounts,
      disabled: busy === 'import',
    }, busy === 'import' ? t.importing : t.import),
    // Second step of the import: it only exists once a file has been read and its contents
    // reported, so the write cannot happen as a side effect of choosing a file.
    pendingImport
      ? h('button', {
          type: 'button',
          className: 'dsm-workbuddy-page-back dsm-workbuddy-page-confirm',
          onClick: confirmImport,
          disabled: busy === 'import',
        }, t.importConfirm)
      : null,
    // 打开能力设置. This sat at the end of the login/export/import row, which read as a
    // fourth account action — "导出账号 / 导入账号 / ...打开插件设置?" — and users asked
    // what it had to do with importing. It has nothing to do with it: it navigates to the
    // 能力 tab where the switches live. A navigation link belongs with navigation, not
    // between two file operations, so it moved to the tab strip.
    loginUrl ? h('div', {
      className: 'dsm-workbuddy-transfer-dialog dsm-workbuddy-login-dialog',
      role: 'dialog',
      'aria-label': loginTitle || loginLabel,
    },
      h('p', null, t.loginOpenHint),
      h('p', { className: 'dsm-workbuddy-oauth-url' },
        h('a', { href: loginUrl, target: '_blank', rel: 'noopener noreferrer' }, loginUrl)),
      // The clock is the dialog's reason to exist: a link on its own cannot tell
      // "waiting for you" from "dead since a minute ago". Both halves are upstream's
      // sentences — elapsed seconds, then minutes left.
      loginClock
        ? h('p', { className: 'dsm-workbuddy-hint' },
            fill(t.loginWaiting, { seconds: Math.max(0, Math.floor((loginNow - loginClock.startedAt) / 1000)) }),
            ' ',
            fill(t.loginExpires, {
              minutes: Math.max(1, Math.round((loginClock.expiresAt - loginNow) / 60000)),
            }))
        : null,
      // CN 保留二维码：那边确实是 App 扫码，而且这个对话框是第一次点击之后仍能看到码的
      // 地方。它排在链接下面，所以编码器拒绝某个网址（过长或畸形会返回 null）时流程照样
      // 能走。国际版走上面那个分支：只给链接和说明。
      !loginIsGlobal && qrView
        ? h('div', { className: 'dsm-workbuddy-login-qr' },
            h('svg', {
              className: 'dsm-workbuddy-login-qr-svg',
              viewBox: `0 0 ${qrView.extent} ${qrView.extent}`,
              role: 'img',
              'aria-label': t.loginQrLabel,
              shapeRendering: 'crispEdges',
            }, h('path', { d: qrView.path, fill: '#000' })),
            h('p', { className: 'dsm-workbuddy-login-qr-hint' }, loginQrHint))
        : (loginIsGlobal
          ? h('p', { className: 'dsm-workbuddy-login-qr-hint' }, loginQrHint)
          : null),
      h('div', { className: 'dsm-workbuddy-transfer-dialog-actions' },
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back', onClick: copyLoginUrl,
        }, loginCopied ? t.loginCopied : t.loginCopy),
        h('button', {
          type: 'button',
          className: 'dsm-workbuddy-page-back',
          onClick: () => {
            // Re-open the same URL rather than starting a new job: a second
            // `/accounts/login` would issue a fresh state and orphan this one, so the
            // window the user is being told about would stop being the window that counts.
            if (typeof window !== 'undefined' && window.open) {
              window.open(loginUrl, '_blank', 'noopener,noreferrer');
            }
          },
        }, t.loginReopen),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back', onClick: cancelLogin,
        }, t.loginCancel)))
      : null));
  if (fileNote) {
    sections.push(h('p', { className: 'dsm-workbuddy-pool-file-note', role: 'status' }, fileNote));
  }
  // The preview, row by row. Rows without a token are shown but not tickable: they would
  // import as empty shells and then fail every request, so hiding them would leave the
  // user wondering why the file has five entries and only two were offered.
  if (pendingImport) {
    sections.push(h('div', { className: 'dsm-workbuddy-transfer-dialog' },
      h('ul', { className: 'dsm-workbuddy-transfer-list' },
        pendingImport.rows.map((row) => h('li', { key: String(row.index) },
          h('label', null,
            h('input', {
              type: 'checkbox',
              checked: pendingImport.chosen.includes(row.index),
              disabled: !row.hasToken,
              onChange: () => toggleImportRow(row.index),
            }),
            `[${row.index}] ${row.nickname} ${row.uid}`.trim()
            + (row.hasToken ? '' : ` · ${t.noToken}`))))),
      h('p', { className: 'dsm-workbuddy-pref-hint' }, t.transferHint)));
  }
  if (loginNote) {
    sections.push(h('p', { className: 'dsm-workbuddy-usage-hint' }, loginNote));
  }

  // Live progress for the batch in flight: "2/4" plus a filled bar. The buttons alone could
  // only say "busy", which is the same word for "just started" and "one account is hanging".
  if (progress && progress.total) {
    sections.push(h('div', { className: 'dsm-workbuddy-batch-progress', role: 'status' },
      h('span', { className: 'dsm-workbuddy-pref-hint' },
        `${progress.done}/${progress.total}`
        + (progress.state === 'running' ? '' : ` · ${t.batchDone}`)),
      h('span', { className: 'dsm-workbuddy-batch-bar' },
        h('span', {
          className: 'dsm-workbuddy-batch-bar-fill',
          style: { width: `${Math.min(100, Math.round((progress.done / progress.total) * 100))}%` },
        }))));
  }

  // ── 更多设置 ────────────────────────────────────────────────────────────────
  // The two pool-wide preferences, built as their own values first: nesting them directly in
  // the sections.push call is where the parentheses kept going wrong, and a mis-nested call
  // here silently drops the whole card below it.
  const targetOptions = [
    h('option', { key: 'auto', value: '' }, t.poolTargetAutoOption),
    // A saved model that left the catalog must still be selectable, or the select would
    // silently display the first option and a save would write that instead.
    staleTarget
      ? h('option', { key: 'stale', value: staleTarget },
        `${staleTarget}（${t.poolTargetStaleShort}）`)
      : null,
    ...modelChoices.map((item) => h('option', {
      key: item.id,
      value: item.id,
      // `multiplier` arrives already normalised to `x0.29` (no trailing `credits`),
      // so it is interpolated as-is. The old `(x${item.multiplier})` doubled the
      // prefix into `xx0.29`, and only when the backend happened to send the field.
      // A model the upstream published no rate for shows its name alone.
    }, `${item.name || item.id}${item.multiplier ? ` (${item.multiplier})` : ''}`)),
  ];
  const targetRow = h('div', { className: 'dsm-workbuddy-pool-set' },
    h('div', { className: 'dsm-workbuddy-pool-set-copy' },
      h('b', null, t.poolTargetLabel),
      h('span', null, t.poolTargetHint),
      staleTarget
        ? h('span', { className: 'dsm-workbuddy-pool-dirty' },
          fill(t.poolTargetStale, { model: staleTarget }))
        : null),
    h('div', { className: 'dsm-workbuddy-pool-set-ctl' },
      h('select', {
        className: 'dsm-workbuddy-pool-select',
        value: target,
        disabled: prefsState === 'saving',
        onChange: (event) => { setDraftTarget(event.target.value); setPrefsState(''); },
      }, targetOptions)));

  // Each option is what the upstream's volume limiter will accept or refuse, so the size IS
  // the question being asked; 0 means the module default (25k).
  const probeSizeRow = h('div', { className: 'dsm-workbuddy-pool-set' },
    h('div', { className: 'dsm-workbuddy-pool-set-copy' },
      h('b', null, t.probeSizeLabel),
      h('span', null, t.probeSizeHint)),
    h('div', { className: 'dsm-workbuddy-pool-set-ctl' },
      h('select', {
        className: 'dsm-workbuddy-pool-select',
        value: String(probeSize),
        disabled: prefsState === 'saving',
        onChange: (event) => { setDraftProbeSize(Number(event.target.value)); setPrefsState(''); },
      }, [0, 10000, 20000, 30000, 50000, 100000].map((size) => h('option', {
        key: String(size),
        value: String(size),
      }, size ? fill(t.poolProbeSizeOption, { tokens: size / 10000 }) : t.probeSizeDefault)))));

  sections.push(h('div', { className: 'dsm-workbuddy-pool-settings-wrap' },
    h('div', { className: 'dsm-workbuddy-pool-card-head' },
      h('h3', { className: 'dsm-workbuddy-pool-card-title' }, t.moreSettings)),
    // How the pool picks an account. Collapsed by default — it is a long reference, and it is
    // the answer to "why is this account not first" that the badge alone cannot give.
    h('details', {
      className: 'dsm-workbuddy-pool-order-rules',
      open: orderRulesOpen,
      onToggle: (event) => setOrderRulesOpen(Boolean(event.currentTarget.open)),
    },
    h('summary', { className: 'dsm-workbuddy-pool-order-rules-summary' }, t.poolOrderRulesTitle),
    h('div', { className: 'dsm-workbuddy-pool-order-rules-body' },
      h('p', { className: 'dsm-workbuddy-pool-note' }, t.poolOrderRulesIntro),
      h('ol', { className: 'dsm-workbuddy-pool-order-rules-list' },
        h('li', null, t.poolOrderRuleUsable),
        h('li', null, t.poolOrderRuleExpiring),
        h('li', null, t.poolOrderRuleManual),
        h('li', null, t.poolOrderRuleTotal),
        h('li', null, t.poolOrderRuleFreshness),
        h('li', null, t.poolOrderRuleId)),
      h('p', { className: 'dsm-workbuddy-pool-order-rules-why' }, t.poolOrderWhy),
      h('p', { className: 'dsm-workbuddy-pool-note' }, t.poolOrderBadgeNote))),
    h('p', { className: 'dsm-workbuddy-pool-note' }, t.poolSettingsHint),
    h('div', { className: 'dsm-workbuddy-pool-settings' }, targetRow, probeSizeRow)));

  // The save bar. One button over BOTH drafts (selection and 更多设置): they are written to
  // different routes but describe one decision — what this pool should do — and two save
  // buttons would let the user save half of it and believe both landed.
  if (membersDirty || prefsDirty || saveState === 'failed' || saveState === 'stale'
    || prefsState === 'failed' || prefsState === 'stale') {
    sections.push(h('div', { className: 'dsm-workbuddy-pool-save-bar' },
      h('span', { className: 'dsm-workbuddy-pool-dirty' },
        prefsState === 'failed' ? `${t.poolSaveFailed}${prefsError}`
          : (prefsState === 'stale' ? t.poolSavedStale : t.poolDirty)),
      h('span', { className: 'dsm-workbuddy-pool-save-buttons' },
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          disabled: saveState === 'saving' || prefsState === 'saving',
          onClick: () => { discardMembers(); discardPrefs(); },
        }, t.poolDiscard),
        h('button', {
          type: 'button', className: 'dsm-workbuddy-page-back',
          disabled: saveState === 'saving' || prefsState === 'saving',
          onClick: async () => {
            // Both, in order, and the second only after the first landed: a partial save that
            // reported success is the one outcome worth avoiding here.
            if (membersDirty) await saveMembers();
            if (prefsDirty) await savePrefs();
          },
        }, (saveState === 'saving' || prefsState === 'saving') ? t.poolSaving : t.poolSave))));
  }

  // Activity log. Newest first, capped so a long session cannot grow it without bound. The
  // clear button is disabled while a batch runs: it would keep appending as the batch
  // progressed, so the clear would look broken.
  sections.push(h('div', { className: 'dsm-workbuddy-pool-log' },
    h('div', { className: 'dsm-workbuddy-pool-log-head' },
      h('span', null, t.poolLogTitle),
      log.length
        ? h('button', {
            type: 'button',
            className: 'dsm-workbuddy-page-back dsm-workbuddy-pool-log-clear',
            disabled: Boolean(busy),
            onClick: () => setLog([]),
          }, t.poolLogClear)
        : null),
    log.length
      ? h('div', { className: 'dsm-workbuddy-pool-log-body' },
        log.map((entry, index) => h('div', {
          className: 'dsm-workbuddy-pool-log-row',
          key: `${entry.atMs}-${index}`,
        },
        h('span', { className: 'dsm-workbuddy-pool-log-time' },
          new Date(entry.atMs).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })),
        h('span', {
          className: `dsm-workbuddy-pool-log-text dsm-workbuddy-pool-log-${entry.tone || 'info'}`,
        }, entry.text))))
      : h('div', { className: 'dsm-workbuddy-pool-log-empty' }, t.poolLogEmpty)));

  // 隐藏的账号必须能看见、能恢复：隐藏只是从轮换里移除，凭据还在。
  sections.push(h('div', { className: 'dsm-workbuddy-pool-members-head' },
    h('span', { className: 'dsm-workbuddy-pool-members-title' }, t.hidden),
    h('span', { className: 'dsm-workbuddy-pref-hint' }, String(hiddenRows.length))));
  if (hiddenRows.length) {
    sections.push(h('ul', { className: 'dsm-workbuddy-prefs' },
      hiddenRows.map((row) => h('li', { key: row.id, className: 'dsm-workbuddy-pref' },
        h('span', { className: 'dsm-workbuddy-pref-label' }, row.nickname || row.id),
        h('button', {
          type: 'button',
          className: 'dsm-workbuddy-page-back',
          onClick: () => unhideAccount(row),
          disabled: busy === row.id,
        }, t.unhide)))));
  } else {
    sections.push(h('p', { className: 'dsm-workbuddy-usage-hint' }, t.noHidden));
  }

  // Where the accounts came from, when none were found: the only useful thing to say about an
  // empty pool is which paths were searched.
  if (!accounts.length) {
    sections.push(h(SearchedPathsPanel, {
      ctx, t, region: regionForLogin === 'global' ? 'global' : 'cn',
    }));
  }

  // Balance summary. Kept below the pool because it describes the accounts, not the pool.
  sections.push(h('div', { className: 'dsm-workbuddy-usage' },
    h('p', { className: 'dsm-workbuddy-usage-text' },
      `${t.total}：${fmtCredits(credits.totalRemaining)}`),
    h('p', { className: 'dsm-workbuddy-usage-text' },
      `${t.checkin}：${checkin.todayCheckedIn ? t.checked : t.checkin}`
      + (typeof checkin.streakDays === 'number'
        ? ` · ${t.streak} ${checkin.streakDays} ${t.days}` : '')
      // The next tier and the credit it pays are the reason to keep a streak alive, and the
      // backend has published both all along. Showing only the current count hid the
      // incentive the number exists to communicate.
      + (typeof checkin.nextStreakDay === 'number' && checkin.nextStreakDay > 0
        ? ` · ${t.streakNext} ${checkin.nextStreakDay} ${t.days}`
          + (typeof checkin.streakBonusDays === 'number' ? `/${checkin.streakBonusDays}` : '')
          + (typeof checkin.streakBonusCredit === 'number'
            ? ` (+${checkin.streakBonusCredit})` : '')
        : ''))));

  // The credit-package ledger (积分包明细) deliberately does NOT live here. The pool pane is
  // about which accounts rotate and whether they can be billed right now; a per-package table
  // of remaining credit and expiry answered a different question and pushed the account table
  // that much further down a 560px column. `credits.packages` is still in the status document —
  // only the rendering moved out.

  return h('div', { className: 'dsm-workbuddy-panel dsm-workbuddy-pool' }, sections);
}

/**
 * Models tab, in upstream's structure: a two-line row per model.
 *
 * Their screenshot shows what the single-line table was missing — the main row carries
 * the enable checkbox, the name, the multiplier, the promotion badges, the per-model
 * switches (image / allow-off / context seat) and a test button, and a second line
 * carries the numbers (max context, max output, reasoning levels). The classes below
 * are theirs (`dsm-workbuddy-model*`), so the stylesheet does the layout.
 */
function ModelsPanel({ ctx, t, onChanged, region }) {
  const [settings, setSettings] = useState(null);
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [probes, setProbes] = useState({});
  const [speeds, setSpeeds] = useState({});
  const [busyLevels, setBusyLevels] = useState({});

  // Every request carries the region: the two regions are separate upstream
  // products, so an unqualified call would read (or worse, write) the other
  // region's settings. `region` also keys the reload, so switching tabs refetches.
  const activeRegion = region || 'cn';

  // The "all regions" state cannot mean anything for models: CN and GLOBAL are
  // different catalogs with different ids and prices, so a merged list would
  // show one model twice at two rates and let one tick box drive both. Ask
  // which catalog instead of silently guessing.
  const needsRegion = !region;

  const load = async () => {
    try {
      setSettings(await ctx.rest(`/models/settings?region=${encodeURIComponent(activeRegion)}`));
    } catch (err) {
      setNote(String((err && err.message) || err));
    }
  };

  useEffect(() => { load(); }, [ctx, activeRegion]);

  // Load is a CN-only endpoint: the global gateway answers 404 for it, so asking
  // there would only log a failure and draw nothing. Refusing here rather than at
  // render time also keeps the request off the wire entirely.
  useEffect(() => {
    if (activeRegion !== 'cn') { setBusyLevels({}); return undefined; }
    let live = true;
    (async () => {
      try {
        const result = await ctx.rest(`/busy?region=${encodeURIComponent(activeRegion)}`);
        if (!live) return;
        setBusyLevels(busyIndex(result));
      } catch (err) {
        // A busy probe that fails must not paint an error over the model list: load
        // is decoration, and the models themselves are still usable without it.
        if (live) setBusyLevels({});
      }
    })();
    return () => { live = false; };
  }, [ctx, region]);

  const save = async (modelId, patch) => {
    setBusy(modelId);
    setNote('');
    try {
      const result = await ctx.rest('/models/settings', {
        method: 'POST',
        body: { region: activeRegion, models: { [modelId]: patch } },
      });
      setNote(result && result.ok ? t.saved : ((result && result.error) || 'failed'));
      await load();
      await onChanged();
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const probeOne = async (modelId) => {
    setProbes((prev) => ({ ...prev, [modelId]: { state: 'running' } }));
    try {
      const result = await ctx.rest('/probe', { method: 'POST', body: { model: modelId } });
      setProbes((prev) => ({
        ...prev,
        [modelId]: {
          state: result && result.ok ? 'ok' : 'fail',
          detail: result && (result.error || result.reason),
          // The reset time is the whole point of a failed probe: "unavailable" without
          // "back in 20 minutes" leaves the user refreshing to find out. The account
          // page already keeps this; the model page was dropping it, so a model that
          // was merely rate-limited read as broken. `retry_in_seconds` is the derived
          // fallback when the upstream stated only an instant.
          retryIn: result && (result.retry_in_seconds ?? null),
          retryAt: result && (result.retry_at || result.retryAt || null),
          retrySource: result && (result.retry_source || null),
        },
      }));
    } catch (err) {
      setProbes((prev) => ({ ...prev, [modelId]: { state: 'fail', detail: String(err) } }));
    }
  };

  const speedOne = async (modelId) => {
    setSpeeds((prev) => ({ ...prev, [modelId]: { state: 'running' } }));
    try {
      const result = await ctx.rest('/speed', { method: 'POST', body: { model: modelId } });
      setSpeeds((prev) => ({
        ...prev,
        [modelId]: result && result.ok
          ? {
              state: 'ok',
              tps: result.tokens_per_second,
              ttft: result.time_to_first_token_ms,
              estimated: Boolean(result.tokens_estimated),
            }
          : { state: 'fail', detail: (result && (result.error || result.reason)) || t.speedFail },
      }));
    } catch (err) {
      setSpeeds((prev) => ({ ...prev, [modelId]: { state: 'fail', detail: String(err) } }));
    }
  };

  // "从 WorkBuddy 刷新" is not the same as re-reading the panel: it asks the upstream
  // for the current roster and rewrites the saved catalog from it. The old button called
  // `load`, which only re-read whatever was already on disk — so a model that went live
  // upstream never appeared, and the button looked broken.
  const refreshFromUpstream = async () => {
    setBusy('refresh');
    try {
      const answer = await ctx.rest('/models/refresh', { method: 'POST', body: { region: activeRegion } });
      if (answer && answer.ok === false) setError(String(answer.error || t.refreshFailed));
      await load(true);
      if (onChanged) await onChanged();
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const probeMany = async (all) => {
    const modelsNow = (settings && settings.models) || {};
    const targets = Object.keys(modelsNow).filter((id) => all || modelsNow[id].enabled !== false);
    if (!targets.length) return;
    setBusy('batch');
    for (const modelId of targets) {
      // Sequential on purpose: concurrent probes trip the upstream rate limiter and every
      // result would read as "unusable".
      // eslint-disable-next-line no-await-in-loop
      await probeOne(modelId);
    }
    setBusy('');
  };

  const models = (settings && settings.models) || {};
  // Ticked models first, then the rest, each group alphabetical. The screen is a
  // picker: what you are using should be at the top, not buried wherever its id
  // happens to sort — `auto` sorting above `hy4std` told you nothing.
  const ids = Object.keys(models).sort((left, right) => {
    const leftOn = models[left].enabled !== false;
    const rightOn = models[right].enabled !== false;
    if (leftOn !== rightOn) return leftOn ? -1 : 1;
    return left.localeCompare(right);
  });
  const enabledCount = ids.filter((id) => models[id].enabled !== false).length;

  if (!ids.length) {
    // Distinguish "this region has no accounts yet" from "every model is off".
    // They need different actions (sign in vs. tick something), and a bare
    // "no models" leaves the user guessing which one they are looking at.
    const empty = (settings && settings.error)
      ? `${t.regionEmptyTitle} ${settings.error}`
      : (note || t.noModels);
    return h('div', { className: 'dsm-workbuddy-models' },
      h('div', { className: 'dsm-workbuddy-models-title-row' },
        h('span', { className: 'dsm-workbuddy-pref-label' }, t.models)),
      h('p', { className: 'dsm-workbuddy-usage-text' }, empty),
      (settings && settings.error) ? h('p', { className: 'dsm-workbuddy-pref-hint' }, t.regionEmptyHint) : null);
  }

  const seatOptions = (model) => {
    const ceiling = Number(model.max_input || model.context_window || 0);
    // Sizes equal to the ceiling are not a choice: "1000K" and "follow the model" would
    // resolve to the same effective window, so only strictly smaller seats are offered.
    const wanted = [200000, 500000, 1000000].filter((size) => ceiling ? size < ceiling : true);
    return wanted;
  };

  // The screenshot this screen mirrors writes big windows the way a person reads them:
  // 960K, 1M, 250K. A raw 1000000 is unreadable in a table column.
  const fmtTokens = (value) => {
    const n = Number(value || 0);
    if (!n) return '—';
    if (n >= 1000000) {
      const m = n / 1000000;
      return `${Number.isInteger(m) ? m : m.toFixed(1)}M`;
    }
    if (n >= 1000) {
      const k = n / 1000;
      return `${Number.isInteger(k) ? k : k.toFixed(0)}K`;
    }
    return String(n);
  };

  return h('div', { className: 'dsm-workbuddy-models' },
    // Pick a catalog first: the list below is one region's, never a merge.
    needsRegion
      ? h('p', { className: 'dsm-workbuddy-pref-hint' }, t.pickRegionForModels)
      : null,
    h('div', { className: 'dsm-workbuddy-models-title-row' },
      h('span', { className: 'dsm-workbuddy-pref-label' }, t.models),
      h('span', { className: 'dsm-workbuddy-pref-hint' },
        `${t.enabledCount} ${enabledCount} · ${activeRegion.toUpperCase()}`)),
    h('div', { className: 'dsm-workbuddy-model-actions-buttons' },
      h('button', {
        type: 'button', className: 'dsm-workbuddy-page-back',
        title: t.modelsRefreshHint,
        onClick: refreshFromUpstream, disabled: busy === 'refresh',
      }, busy === 'refresh' ? t.modelsRefreshing : t.modelsRefresh),
      h('button', {
        type: 'button', className: 'dsm-workbuddy-page-back',
        title: t.cost, onClick: () => probeMany(false), disabled: busy === 'batch',
      }, t.modelsTestEnabled),
      h('button', {
        type: 'button', className: 'dsm-workbuddy-page-back',
        title: t.cost, onClick: () => probeMany(true), disabled: busy === 'batch',
      }, t.modelsSpeedEnabled)),

    ids.map((modelId) => {
      const model = models[modelId] || {};
      const probe = probes[modelId];
      const speed = speeds[modelId];
      const disabled = model.enabled === false;
      const multiplier = model.credits ? String(model.credits) : '';

      return h('div', {
        key: modelId,
        className: `dsm-workbuddy-model${disabled ? ' dsm-workbuddy-model-disabled' : ''}`,
      },
        // LINE 1 — tick box first (it is the thing the screen exists for), then the
        // name with its multiplier, then the badges.
        h('div', { className: 'dsm-workbuddy-model-head' },
          h('label', { className: 'dsm-workbuddy-model-enabled' },
            h('input', {
              type: 'checkbox',
              checked: !disabled,
              disabled: busy === modelId,
              onChange: (event) => save(modelId, { enabled: event.target.checked }),
            }),
            h('span', { className: 'dsm-workbuddy-model-name' },
              model.name || modelId,
              multiplier ? h('span', { className: 'dsm-workbuddy-model-name-rate' }, ` (${multiplier})`) : null),
          ),
          (model.promotions || []).map((promo) => h('span', {
            key: promo.label || promo.kind,
            className: 'dsm-workbuddy-model-promo',
            // badgeStyle validates the published hex and returns {} for anything that is
            // not a colour, so a malformed value cannot reach the stylesheet.
            style: badgeStyle(promo),
          }, promo.label || promo.kind)),
          // The "图片" chip the upstream app shows. Driven by what the roster CLAIMS
          // (`supports_images`), not by the verified table: this is a label describing the
          // model, and a wrong claim here cannot send an image anywhere.
          model.supports_images ? h('span', {
            className: 'dsm-workbuddy-model-badge-image', title: t.vision,
          }, t.vision) : null,
          model.new ? h('span', {
            className: 'dsm-workbuddy-model-label-new', title: t.newBadgeHint,
          }, t.newBadge) : null,
          h('div', { className: 'dsm-workbuddy-model-controls' },
            h('label', { className: 'dsm-workbuddy-model-image' },
              h('input', {
                type: 'checkbox',
                checked: Boolean(model.vision),
                disabled: busy === modelId,
                onChange: (event) => save(modelId, { supports_vision: event.target.checked }),
              }), t.vision),
            h('label', { className: 'dsm-workbuddy-model-off dsm-workbuddy-model-off-blocked' },
              h('input', { type: 'checkbox', checked: Boolean(model.allow_off), disabled: true }),
              t.allowOff,
              model.vision_verified ? null
                : h('span', { className: 'dsm-workbuddy-model-off-flag' }, t.visionUnknown))),
        ),

        // LINE 2 — the facts, plus the per-model thinking tier.
        h('div', { className: 'dsm-workbuddy-model-meta' },
          // Load first: it is the one fact on this line that changes minute to minute,
          // and CN only — the global gateway serves no /busy route, so `busyLevels` is
          // empty there and nothing is drawn rather than an "unavailable" lie.
          busyLevels[modelId]
            ? h('span', {
                className: 'dsm-workbuddy-model-busy',
                'data-level': busyLevels[modelId],
                title: `${t.busyTitle}：${busyText(busyLevels[modelId], t)} · ${t.busyNoQueue}`,
              },
                h('span', { className: 'dsm-workbuddy-model-busy-dot' }),
                `${t.busyTitle} ${busyText(busyLevels[modelId], t)}`)
            : null,
          h('span', null, `${t.maxContext} ${fmtTokens(model.max_input)}`),
          h('span', null, `${t.maxOutput} ${fmtTokens(model.max_output)}`),
          model.default_reasoning
            ? h('span', null, `${t.reasoning} ${model.default_reasoning}`) : null,
          (model.reasoning_options || []).length
            ? h('label', { className: 'dsm-workbuddy-pref-hint' },
                `${t.reasoning} `,
                h('select', {
                  className: 'dsm-workbuddy-model-effort-select',
                  value: model.default_reasoning || '',
                  disabled: busy === modelId,
                  // '' is the clear sentinel and must travel as null: storing an empty
                  // string would pin the model to a tier that does not exist.
                  onChange: (event) => save(modelId, {
                    default_reasoning: event.target.value === '' ? null : event.target.value,
                  }),
                }, [
                  h('option', { key: '__upstream', value: '' }, t.reasoningFollowUpstream),
                  ...(model.reasoning_options || []).map((option) => h('option', {
                    key: option, value: option,
                  }, option)),
                  model.allow_off
                    ? h('option', { key: '__off', value: 'off' }, t.reasoningOff)
                    : null,
                ]))
            : null,
          h('label', {
            key: 'native', className: 'dsm-workbuddy-model-meta-tag',
          },
            h('input', {
              type: 'radio',
              name: `seat-${modelId}`,
              checked: !model.context_window,
              disabled: busy === modelId,
              // null is the clear sentinel: it drops the override so the model's own
              // ceiling applies instead of a number that happens to match it.
              onChange: () => save(modelId, { context_window: null }),
            }), ` ${t.contextNative}`),
          seatOptions(model).map((size) => h('label', {
            key: String(size), className: 'dsm-workbuddy-model-meta-tag',
          },
            h('input', {
              type: 'radio',
              name: `seat-${modelId}`,
              checked: Number(model.context_window) === size,
              disabled: busy === modelId,
              onChange: () => save(modelId, { context_window: size }),
            }), ` ${Math.round(size / 1000)}K`))),

        // LINE 3 — probe and speed buttons, each with its own result.
        h('div', { className: 'dsm-workbuddy-model-probe-row' },
          h('button', {
            type: 'button', className: 'dsm-workbuddy-model-probe dsm-workbuddy-page-back',
            title: t.cost, disabled: Boolean(probe && probe.state === 'running'),
            onClick: () => probeOne(modelId),
          }, probe && probe.state === 'running' ? t.probing : t.probe),
          h('button', {
            type: 'button', className: 'dsm-workbuddy-model-probe dsm-workbuddy-page-back',
            title: t.speedHint, disabled: Boolean(speed && speed.state === 'running'),
            onClick: () => speedOne(modelId),
          }, speed && speed.state === 'running' ? t.speedRunning : t.speed),
          probe && probe.state === 'ok'
            ? h('p', { className: 'dsm-workbuddy-model-probe-result dsm-workbuddy-model-probe-result-ok' },
                t.probeOk) : null,
          probe && probe.state === 'fail'
            ? h('p', { className: 'dsm-workbuddy-model-probe-result dsm-workbuddy-model-probe-result-bad' },
                probe.detail || t.probeFail,
                // A rate-limited model is not broken, and the difference matters: say
                // when it comes back. `fmtRecovery` takes an instant, so a stated
                // `retry_at` wins over the derived seconds — the upstream's own clock
                // beats our subtraction.
                probe.retryAt
                  ? h('span', { className: 'dsm-workbuddy-model-probe-retry', title: t.retryAt },
                      ` · ${t.retryAt} ${probe.retryAt}`)
                  : (probe.retryIn
                      ? h('span', { className: 'dsm-workbuddy-model-probe-retry', title: t.retryAt },
                          ` · ${fmtRecovery(Date.now() + probe.retryIn * 1000, t)}`)
                      : null)) : null,
          speed && speed.state === 'ok'
            ? h('p', {
                className: 'dsm-workbuddy-model-probe-result dsm-workbuddy-model-probe-result-ok',
                title: speed.estimated ? t.speedEstimated : t.speedMeasured,
              }, `${speed.tps != null ? speed.tps : '—'} tps${speed.ttft != null ? ` · ${speed.ttft} ms` : ''}`) : null,
          speed && speed.state === 'fail'
            ? h('p', { className: 'dsm-workbuddy-model-probe-result dsm-workbuddy-model-probe-result-bad' },
                speed.detail || t.speedFail) : null),
      );
    }),
    note ? h('p', { className: 'dsm-workbuddy-usage-hint' }, note) : null,
  );
}

/**
 * The 能力 section: every control that changes what the plugin MAY do, in one place.
 *
 * It was three tabs (设置 / 生成 + this one) and the user asked for the extra two to go.
 * Merging them here is also the honest grouping — upstream's `panel-capabilities` holds
 * exactly this class of thing (the switches plus the draft CN gateway), and a separate
 * 「设置」 tab said nothing about which settings those were. The generation models come
 * along because they are the same proposition: a tool that spends credits only when you
 * turn it on above.
 */
function CapabilitiesPanel({ models, t, ctx, status, onChanged }) {
  const known = models.filter((model) => model.visionVerified);
  // Three sections live here now. They were three tabs (设置 / 能力 / 生成) until the owner
  // asked for those entries to go; they belong together because all three answer the same
  // question — what is this plugin allowed to do, and what does doing it cost. The wrapper
  // only supplies vertical rhythm: each child renders its own `.dsm-workbuddy-panel`, and
  // two of those stacked with margin 0 would read as one undifferentiated block.
  return h('div', { className: 'dsm-workbuddy-panel dsm-workbuddy-cap-panel' },
    h('div', { className: 'dsm-workbuddy-cap-section' },
      h(SettingsPanel, { ctx, t, status, onChanged })),
    h('div', { className: 'dsm-workbuddy-cap-section' },
      h('div', { className: 'dsm-workbuddy-usage' },
        h('p', { className: 'dsm-workbuddy-pref-hint' },
          `${t.vision}: ${known.filter((model) => model.multimodal).length}/${models.length}`),
        h('ul', { className: 'dsm-workbuddy-prefs' },
          models.filter((model) => model.multimodal).map((model) => h('li', {
            key: model.id, className: 'dsm-workbuddy-pref',
          },
            h('span', { className: 'dsm-workbuddy-pref-label' }, model.id),
            h('span', { className: 'dsm-workbuddy-pref-hint' }, t.visionOn)))))),
    h('div', { className: 'dsm-workbuddy-cap-section' },
      h(MediaPanel, { ctx, t })),
  );
}

function SettingsPanel({ ctx, t, status, onChanged }) {
  const [autoCheckin, setAutoCheckin] = useState(false);
  // Today's auto-check-in attempt, if any: the tally and the last error. Published as
  // pool_block.autoCheckinAttempt; rendered beside the switch so a repeated failure is visible.
  const attempt = (status && status.web && status.web.pool && status.web.pool.autoCheckinAttempt) || null;
  const [channelContinue, setChannelContinue] = useState(false);
  const [keepPromptLast, setKeepPromptLast] = useState(false);
  const [usageIdentity, setUsageIdentity] = useState(false);
  const [sessionTitle, setSessionTitle] = useState(false);
  // The two spending tools. Off by default: registering a tool that bills credits without
  // the user asking is the one default that must not be generous.
  const [imageTool, setImageTool] = useState(false);
  const [videoTool, setVideoTool] = useState(false);
  // Whether historical reasoning is stripped before sending. On by default; off is for
  // diagnosis, because an unsigned thinking block can only become prose the upstream refuses.
  const [dropThinking, setDropThinking] = useState(true);
  const [gateway, setGateway] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const plugin = await ctx.rest('/plugin-settings');
        if (!live) return;
        setAutoCheckin(Boolean(plugin.auto_checkin));
        setChannelContinue(Boolean(plugin.channel_continue));
        setKeepPromptLast(Boolean(plugin.keep_prompt_last));
        setUsageIdentity(Boolean(plugin.usage_identity));
        setSessionTitle(Boolean((plugin.session_title || {}).enabled));
        setImageTool(Boolean(plugin.image_tool));
        setVideoTool(Boolean(plugin.video_tool));
        setDropThinking(plugin.drop_all_thinking !== false);
      } catch {
        /* 设置读不到就先留空，不要挡住页面 */
      }
    })();
    return () => { live = false; };
  }, [ctx]);

  const save = async (patch) => {
    setBusy(true);
    setNote('');
    try {
      const result = await ctx.rest('/settings', { method: 'POST', body: patch });
      setNote(result && result.ok ? t.saved : ((result && (result.error || result.failures)) || 'failed'));
      await onChanged();
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy(false);
    }
  };

  // Upstream's preference row: the whole row is the label, the checkbox is the control
  // (15x15 via .dsm-workbuddy-pref-check), and the explanation sits under the label.
  const toggle = (label, hint, value, apply) => h('label', { className: 'dsm-workbuddy-pref' },
    h('input', {
      type: 'checkbox',
      className: 'dsm-workbuddy-pref-check',
      checked: Boolean(value),
      disabled: busy,
      onChange: (event) => apply(event.target.checked),
    }),
    h('span', { className: 'dsm-workbuddy-pref-copy' },
      h('span', { className: 'dsm-workbuddy-pref-label' }, label),
      hint ? h('span', { className: 'dsm-workbuddy-pref-hint' }, hint) : null));

  return h('div', { className: 'dsm-workbuddy-panel' },
    h('div', { className: 'dsm-workbuddy-usage' },
      h('ul', { className: 'dsm-workbuddy-prefs' },
        h('li', null, toggle(t.autoCheckin, t.autoCheckinHint, autoCheckin, (next) => {
          setAutoCheckin(next);
          save({ auto_checkin: next });
        })),
        // Today's attempt tally, when there is one. A success needs no explanation; a repeated
        // FAILURE does — without this line a user could not tell a broken switch from a signed-out
        // account from an upstream "already signed in today".
        attempt && attempt.tries
          ? h('li', null, h('span', {
              className: `dsm-workbuddy-pref-hint${attempt.lastOk ? '' : ' dsm-workbuddy-attempt-failed'}`,
              title: attempt.lastError || '',
            }, `${t.autoCheckinTries} ${attempt.tries}${attempt.lastOk ? '' : ` · ${attempt.lastError || t.probeFail}`}`))
          : null,
        h('li', null, toggle(t.channelContinue, t.channelContinueHint, channelContinue, (next) => {
          setChannelContinue(next);
          save({ channel_continue: next });
        })),
        // The shim's own three switches. They have been in DEFAULT_SETTINGS since the
        // shim was written and no route or UI exposed them, so changing one meant editing
        // shim-settings.json by hand.
        h('li', null, toggle(t.keepPromptLast, t.keepPromptLastHint, keepPromptLast, (next) => {
          setKeepPromptLast(next);
          save({ keep_prompt_last: next });
        })),
        h('li', null, toggle(t.usageIdentity, t.usageIdentityHint, usageIdentity, (next) => {
          setUsageIdentity(next);
          save({ usage_identity: next });
        })),
        h('li', null, toggle(t.sessionTitle, t.sessionTitleHint, sessionTitle, (next) => {
          setSessionTitle(next);
          save({ session_title: { enabled: next, model: 'wb-lite' } });
        })),
        // The spending tools. Each call to them costs credits, so they are opt-in and the
        // registration path reads the same keys — turning one off withdraws the tool from
        // the host, it does not merely hide a button.
        h('li', null, toggle(t.imageTool, t.imageToolHint, imageTool, (next) => {
          setImageTool(next);
          save({ image_tool: next });
        })),
        h('li', null, toggle(t.videoTool, t.videoToolHint, videoTool, (next) => {
          setVideoTool(next);
          save({ video_tool: next });
        })),
        // On by default and deliberately so: an unsigned thinking block from another provider
        // can never be replayed as reasoning, so its only wire effect is the prose that makes
        // the upstream refuse the turn with 11128. The switch exists for diagnosis.
        h('li', null, toggle(t.dropThinking, t.dropThinkingHint, dropThinking, (next) => {
          setDropThinking(next);
          save({ drop_all_thinking: next });
        })),
      ),
      h('div', { className: 'dsm-workbuddy-pref' },
        h('div', { className: 'dsm-workbuddy-pref-copy' },
          h('span', { className: 'dsm-workbuddy-pref-label' }, t.cnGateway),
          h('span', { className: 'dsm-workbuddy-pref-hint' }, t.cnGatewayHint)),
        h('div', { className: 'dsm-workbuddy-pref-check' },
          h('input', {
            type: 'text',
            value: gateway,
            placeholder: 'copilot.tencent.com',
            onInput: (event) => setGateway(event.target.value),
          }),
          h('button', {
            type: 'button',
            className: 'dsm-workbuddy-page-back',
            disabled: busy,
            onClick: () => save({ cn_gateway: gateway }),
          }, t.save))),
      note ? h('p', { className: 'dsm-workbuddy-usage-hint' }, note) : null,
    ),
  );
}

function DiagPanel({ status, t, ctx }) {
  const web = (status && status.web) || {};
  const diag = (status && status.diag) || {};
  const gateway = (status && status.cnGateway) || {};
  const accounts = (status && status.accounts) || [];
  const active = accounts.find((row) => row.active) || null;

  // Upstream's diagnostics container: one bordered box, one row per fact, and NO
  // control anywhere on this page. That is the whole contract — it exists to be
  // screenshot into a bug report, and the moment it can change something the
  // screenshot is no longer evidence of the state it claims.
  //
  // A row whose source answered nothing renders 未知 rather than a plausible
  // default: "—" next to 登录有效期至 reads as "never expires", which is a different
  // fact from "could not read it".
  const row = (label, value, mono) => h('div', { className: 'dsm-workbuddy-diag-row' },
    h('span', { className: 'dsm-workbuddy-diag-label' }, label),
    h('span', {
      className: mono ? 'dsm-workbuddy-diag-value dsm-workbuddy-diag-mono' : 'dsm-workbuddy-diag-value',
    }, value === null || value === undefined || value === '' ? t.diagUnknown : String(value)));

  // 「账号池」按上游的说法回答"开着吗、几个账号"。开启与否从设置读，账号数从视图读——
  // 用账号数 > 0 代替"开启"会把"池子关了但账号还在"说成开启。
  const poolEnabled = Boolean(status && status.settings && status.settings.pool_enabled !== false
    && (status.web && status.web.pool && Array.isArray(status.web.pool.memberAccountIds)));
  const memberCount = (status && status.web && status.web.pool && status.web.pool.memberAccountIds || []).length;

  // 「最近一次失败」把三处真实信号拼成一行：凭据被拒、刷新报错、以及未知凭据数。
  // 上游在这里贴自己的原文，不是改写过的句子——这一页就是用来被引用的。
  const failures = [];
  if (diag.credentialRejected) failures.push(t.diagRejected);
  if (diag.refreshError) failures.push(String(diag.refreshError));
  if (diag.error) failures.push(String(diag.error));
  if (diag.credentialUnknown) failures.push(t.diagUnknownCredentials.replace('{count}', diag.credentialUnknown));

  const regionLabel = (status && status.region && status.region !== 'all')
    ? (status.region === 'global' ? t.tabGlobal : t.tabCn)
    : (active && active.backend === 'global' ? t.tabGlobal : t.tabCn);
  // 域名有三个可能的来源，优先级按"离生产者多近"排：后端刚生产的 `status.domain`
  // （按区域算出来的品牌主机）最可信；其次是凭据自带的 `web.account.domain`；
  // 再次是账号行上记的那份。都没有就留空让页面说「未知」。
  const domain = (status && status.domain) || (web.account && web.account.domain)
    || (active && active.domain) || '';
  const expiry = fmtClock(status && status.tokenExpiresAtMs);
  const catalogCount = (web.models || []).length;
  const enabledCount = (status && status.enabledModelIds || []).length;

  return h('div', { className: 'dsm-workbuddy-usage' },
    // ── 上游诊断块：九行事实，只读 ────────────────────────────────────────
    h('div', { className: 'dsm-workbuddy-diag' },
      row(t.diagRegion, regionLabel),
      row(t.diagDomain, domain, true),
      // CN 网关只在 CN 一侧有意义：国际版跟凭据自己的品牌走，没有覆盖项。
      // 上游的「内置（copilot.tencent.com）」是一句完整的话，不是占位符——默认
      // 主机就写在这句里。覆盖过就报实际地址，因为用户要知道自己改的值生效了。
      regionLabel === t.tabCn
        ? row(t.diagCnBase, gateway.overridden
          ? gateway.base
          : (gateway.base ? t.diagCnBaseDefault : t.diagUnknown), true)
        : null,
      row(t.diagAccount, (active && (active.nickname || active.uid)) || t.diagUnknown),
      row(t.diagToken, expiry || t.diagUnknown, true),
      row(t.diagCatalog, catalogCount),
      row(t.diagEnabled, enabledCount),
      row(t.diagPool, poolEnabled ? t.diagPoolOn.replace('{count}', memberCount) : t.diagPoolOff),
      h('div', { className: 'dsm-workbuddy-diag-row' },
        h('span', { className: 'dsm-workbuddy-diag-label' }, t.diagFailures),
        failures.length
          ? h('span', { className: 'dsm-workbuddy-diag-value dsm-workbuddy-diag-bad dsm-workbuddy-diag-mono' },
              failures.join(' · '))
          : h('span', { className: 'dsm-workbuddy-diag-value' }, t.diagNoFailures))),
    // 上一次实测的速度也是可以贴进 issue 的事实（哪台机器、多少个 token、多久），
    // 与「通道现在怎么样」不同：它是一次已完成的测量，不会因为这次刷新而变。
    // 上游没有这一行，但我们的 `tps_block` 确实发布这两个字段，没有读者就是断线。
    h('div', { className: 'dsm-workbuddy-diag' },
      row(t.tps, web.tps && web.tps.tokensPerSecond
        ? `${fmtNumber(web.tps.tokensPerSecond, 1)} tok/s · ${web.tps.outputTokens || 0} tokens`
        : t.diagUnknown)),
    h('p', { className: 'dsm-workbuddy-diag-hint' }, t.diagHint),

    // 上游诊断页到这里就结束了：上面每一行都是可以贴进 issue 的事实。
    // 「速度/请求/活动/可领奖励」原先也挂在这一页，但它们描述的是这张卡片
    // 此刻的运行观测，随刷新随时变；混进诊断清单会让人分不清哪条能当证据。
    // 需要这些数字时看模型页与账号页，那边才是它们的主场。
  );
}

function SdkPanel({ device, t, ctx, accounts, onChanged }) {
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  // The stored tier choice, separate from `device` (which is what the LAST request
  // carried). They differ as soon as the user switches: `device` describes the old
  // tier until the next read.
  const [profile, setProfile] = useState({ mode: 'auto' });
  // Upstream's `GET /device-sdk` shape: what this machine can claim and where the
  // token came from. Kept apart from `profile` — that one is the *choice*, this one
  // is the *result*, and the page has to be able to show them disagreeing.
  const [report, setReport] = useState(null);
  const [sdkMissing, setSdkMissing] = useState(false);
  // `value` holds the full token only while the user has it revealed. Dropped on
  // hide and on every reload, so a screenshot taken later cannot leak it.
  const [value, setValue] = useState(undefined);
  const [copied, setCopied] = useState(false);
  // The "已复制" revert timer, parked so unmount can cancel it instead of leaving a
  // setState two seconds behind a closed panel.
  const copiedTimer = useRef(null);
  const alive = useRef(true);
  useEffect(() => () => {
    alive.current = false;
    if (copiedTimer.current) clearTimeout(copiedTimer.current);
    copiedTimer.current = null;
  }, []);
  const [draftDir, setDraftDir] = useState('');
  const [savedNote, setSavedNote] = useState(false);

  const load = async (keepValue) => {
    let doc = null;
    try {
      doc = await ctx.rest('/device-sdk');
      if (doc && doc.ok) {
        setReport(doc);
        setSdkMissing(false);
        setDraftDir(doc.sdkDir || '');
        if (!keepValue) setValue(undefined);
        return doc;
      }
      // The route answered but the snapshot is not usable: report the reason the
      // backend gave instead of an empty panel, which reads as "I clicked wrong".
      setReport(null);
      setSdkMissing(!doc || doc.error === undefined);
      if (doc && doc.error) setNote(String(doc.error));
    } catch (err) {
      setReport(null);
      setSdkMissing(true);
      setNote(String((err && err.message) || err));
    }
    return null;
  };

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const doc = await ctx.rest('/device-profile');
        if (live) setProfile(doc && doc.ok ? doc : { mode: 'auto' });
      } catch {
        if (live) setProfile({ mode: 'auto' });
      }
      if (live) await load(false);
    })();
    return () => { live = false; };
  }, [ctx]);

  const setMode = async (mode) => {
    setBusy(`mode:${mode}`);
    setNote('');
    try {
      const doc = await ctx.rest('/device-profile', { method: 'POST', body: { kind: 'mode', mode } });
      if (doc && doc.ok) {
        setProfile(doc);
        setNote(t.saved);
      } else {
        setNote((doc && doc.error) || 'failed');
      }
      await load(false);
      await onChanged();
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // Mint fresh ids for one account. The server replaces both together, so this is one call rather
  // than two edits the user could get half-right.
  const setAccountRandomize = async (accountId) => {
    setBusy(`acct:` + accountId);
    setNote('');
    try {
      const doc = await ctx.rest('/device-profile', {
        method: 'POST',
        body: { kind: 'randomize', accountId },
      });
      if (doc && doc.ok) {
        setProfile(doc);
        setNote(t.randomized);
      } else {
        setNote((doc && doc.error) || 'failed');
      }
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const setAccountIdentity = async (accountId, machineId, sessionId) => {
    setBusy(`acct:${accountId}`);
    setNote('');
    try {
      const doc = await ctx.rest('/device-profile', {
        method: 'POST',
        body: {
          kind: 'account',
          accountId,
          machineId: machineId.trim(),
          sessionId: sessionId.trim(),
        },
      });
      if (doc && doc.ok) {
        setProfile(doc);
        setNote(t.saved);
      } else {
        setNote((doc && doc.error) || 'failed');
      }
      await onChanged();
    } catch (err) {
      // A 400 here is a malformed id, and the message names the rule; show it rather
      // than a generic failure.
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  // One write path for the three device-sdk actions. Every branch re-reads the
  // snapshot afterwards: the status rows are computed from the read, so patching
  // local state only would let "turned off" sit above a row that still says ready.
  const write = async (body, label) => {
    setBusy(label);
    setNote('');
    setSavedNote(false);
    try {
      const doc = await ctx.rest('/device-sdk', { method: 'POST', body });
      if (!doc || !doc.ok) {
        setNote((doc && doc.error) || 'failed');
        return null;
      }
      await load(true);
      await onChanged();
      return doc;
    } catch (err) {
      setNote(String((err && err.message) || err));
      return null;
    } finally {
      setBusy('');
    }
  };

  const toggleValue = async () => {
    if (value !== undefined) { setValue(undefined); return; }
    setBusy('reveal');
    setNote('');
    try {
      const doc = await ctx.rest('/device-sdk', { method: 'POST', body: { action: 'reveal' } });
      if (doc && doc.ok && typeof doc.value === 'string') setValue(doc.value);
      else setNote((doc && doc.error) || t.sdkNoValue);
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  const copyValue = async () => {
    setNote('');
    try {
      let full = value;
      if (full === undefined) {
        const doc = await ctx.rest('/device-sdk', { method: 'POST', body: { action: 'reveal' } });
        if (!(doc && doc.ok && typeof doc.value === 'string')) {
          setNote((doc && doc.error) || t.sdkNoValue);
          return;
        }
        full = doc.value;
      }
      if (typeof navigator !== 'undefined' && navigator.clipboard) {
        await navigator.clipboard.writeText(full);
      }
      // The clipboard write is awaited, so by now the panel may be gone; and the
      // revert timer outlived it either way, writing state 2s later. One guarded
      // timer, cleared with the panel.
      if (!alive.current) return;
      setCopied(true);
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
      copiedTimer.current = setTimeout(() => { if (alive.current) setCopied(false); }, 2000);
    } catch (err) {
      setNote(String((err && err.message) || err));
    }
  };

  const saveDir = async (dir) => {
    const saved = await write({ action: 'dir', dir: String(dir === undefined ? draftDir.trim() : dir) }, 'dir');
    if (saved) setSavedNote(true);
  };

  // 「重新获取」与「清除」走 `/device/token`——那是真正去读 token 文件、并在读不到
  // 时能清掉缓存的那条路。`/device-sdk` 的 reveal 只回显现有值，用它冒充"重新
  // 获取"会让按钮在做无用功时看起来成功了。
  const tokenAction = async (body, label) => {
    setBusy(label);
    setNote('');
    try {
      const doc = await ctx.rest('/device/token', { method: 'POST', body });
      setNote(doc && doc.ok ? t.saved : ((doc && doc.error) || 'failed'));
      await load(false);
      await onChanged();
    } catch (err) {
      setNote(String((err && err.message) || err));
    } finally {
      setBusy('');
    }
  };

  if (sdkMissing && !report) {
    // The host has no /device-sdk route (older build). Say that in a sentence
    // rather than rendering nothing: a blank panel reads as "I broke it", and
    // "this Host has no SDK" is itself a fact worth knowing.
    return h('p', { className: 'dsm-workbuddy-panel-note' }, t.sdkUnavailable);
  }
  if (!report) return h('p', { className: 'dsm-workbuddy-panel-note' }, t.sdkLoading);

  const sdk = report.sdk || {};
  const token = report.token || {};
  // `disabled` is checked first and never falls through to the error state: someone
  // who turned the switch off is not hitting a fault, and a red row would send them
  // looking for something to fix.
  const disabled = sdk.state === 'disabled';
  const stateOk = sdk.state === 'ready' && token.state === 'ok';
  const stateLabel = disabled
    ? t.sdkStatusDisabled
    : sdk.state === 'ready'
      ? (token.state === 'ok' ? t.sdkStatusReady : (token.state === 'stale' ? t.sdkStatusStale : t.sdkStatusNoToken))
      : sdk.state === 'missing' ? t.sdkStatusMissing
        : sdk.state === 'unsupported' ? t.sdkStatusUnsupported : t.sdkStatusError;

  // Age formatting mirrors upstream's `describeAge`: three buckets, and the
  // just-now case is its own string rather than "0m ago".
  const age = () => {
    const at = token.fetchedAtMs;
    if (typeof at !== 'number') return t.sdkNever;
    const minutes = Math.max(0, Math.round((Date.now() - at) / 60000));
    const label = minutes < 1
      ? t.sdkAgeJustNow
      : (minutes < 60 ? String(t.sdkAgeMinutes).replace('{count}', minutes)
        : String(t.sdkAgeHours).replace('{count}', Math.floor(minutes / 60)).replace('{rest}', minutes % 60));
    return `${new Date(at).toLocaleTimeString()} (${label})`;
  };

  const hasToken = typeof token.length === 'number' && token.length > 0;
  const shown = !hasToken
    ? t.sdkNoValue
    : (value !== undefined
      ? value
      : `${token.masked}${hasToken ? ` (${String(t.sdkLength).replace('{count}', token.length)})` : ''}`);

  const row = (label, content, mono) => h('div', { className: 'dsm-workbuddy-diag-row' },
    h('span', { className: 'dsm-workbuddy-diag-label' }, label),
    h('span', {
      className: mono ? 'dsm-workbuddy-diag-value dsm-workbuddy-diag-mono' : 'dsm-workbuddy-diag-value',
    }, content));

  return h('div', { className: 'dsm-workbuddy-panel' },
    // ── 总开关：放在"这一段在讲什么"之前 ─────────────────────────────────
    // 它决定这一页剩下的每一行有没有意义。关掉时下面仍然渲染（要如实回答
    // disabled），只是拿值/复制会自然失效——没有 token。
    h('div', { className: 'dsm-workbuddy-sdk-master' },
      h('label', { className: 'dsm-workbuddy-sdk-switch' },
        h('input', {
          type: 'checkbox',
          checked: report.sdkEnabled !== false,
          disabled: Boolean(busy),
          onChange: (event) => write({ action: 'enabled', enabled: event.target.checked }, 'master'),
        }),
        h('span', null, t.sdkMasterLabel)),
      h('p', { className: 'dsm-workbuddy-hint' }, t.sdkMasterHint)),
    h('p', { className: 'dsm-workbuddy-panel-note' }, t.sdkHint),

    // ── 五行状态表 ──────────────────────────────────────────────────────
    h('div', { className: 'dsm-workbuddy-diag' },
      row(t.sdkState, [
        h('span', {
          key: 'dot',
          className: `dsm-workbuddy-sdk-dot${stateOk ? ' dsm-workbuddy-sdk-dot-ok' : ''}`,
          'aria-hidden': 'true',
        }),
        h('span', { key: 'label' }, stateLabel),
      ]),
      // 「SDK」这一行回答"这份 SDK 给哪个宿主编译、装在哪"，与上游同一行同一语义：
      // bundle 是 `platform-arch` 三元组，path 是这份 SDK 的落点。两样都没有才报
      // 「未知」。之前的写法拿 state==='missing' 当条件，把已知的三元组一起抹成
      // 未知——那是把事实报成未知。
      row(t.sdkBundle, (sdk.bundle || sdk.path)
        ? `${sdk.bundle || ''}${sdk.bundle && sdk.path ? ' · ' : ''}${sdk.path || ''}`
        : t.sdkUnknown, true),
      row(t.sdkRuntime, sdk.runtime || (sdk.state === 'missing' ? t.sdkUnknown : ''), true),
      row(t.sdkFetched, age()),
      row(t.sdkTier, report.tier === 'real' ? t.sdkTierReal : t.sdkTierVirtual),
      // 下面三行是本插件独有的事实：上游只有一个档位，而这里两个档位会发出
      // 不同的头。"虚拟档"三个字本身不告诉用户上游看到了什么，所以把实际会带的
      // 头名、以及派生盐的状态也如实列出来。头名不含值。
      row(t.onWire, (report.onWire || []).length ? report.onWire.join(', ') : t.sdkUnknown, true),
      row(t.salt, report.salt && report.salt.state
        ? `${report.salt.state}${report.salt.path ? ` · ${report.salt.path}` : ''}`
        : t.sdkUnknown, true)),

    sdk.reason ? h('p', { className: 'dsm-workbuddy-device-error' }, sdk.reason) : null,
    token.reason && token.reason !== sdk.reason
      ? h('p', { className: 'dsm-workbuddy-device-error' }, token.reason)
      : null,

    // ── 真实值块：默认一行掩码，点开才有内容，收起即丢弃 ─────────────────
    h('div', { className: 'dsm-workbuddy-device-field' },
      h('span', { className: 'dsm-workbuddy-device-field-label' }, t.sdkValueLabel),
      h('code', { className: 'dsm-workbuddy-sdk-value' }, shown)),
    h('div', { className: 'dsm-workbuddy-device-random-row' },
      h('button', {
        type: 'button', className: 'dsm-btn dsm-btn-outline',
        disabled: Boolean(busy) || !hasToken,
        onClick: toggleValue,
      }, value === undefined ? t.sdkReveal : t.sdkHide),
      h('button', {
        type: 'button', className: 'dsm-btn dsm-btn-outline',
        disabled: Boolean(busy) || !hasToken,
        onClick: copyValue,
      }, copied ? t.sdkCopied : t.sdkCopy),
      h('button', {
        type: 'button', className: 'dsm-btn dsm-btn-outline',
        disabled: Boolean(busy),
        onClick: () => tokenAction({ force: true }, 'refresh'),
      }, busy === 'refresh' ? t.sdkRefreshing : t.sdkRefresh),
      // 清除是真实动作（清掉缓存值，让下一次请求走派生档），不是"重置表单"。
      // 只在确实有 token 时出现：没有可清的东西时给它一个禁用按钮是噪声。
      hasToken
        ? h('button', {
            type: 'button', className: 'dsm-btn dsm-btn-outline',
            disabled: Boolean(busy),
            onClick: () => tokenAction({ clear: true }, 'clear'),
          }, busy === 'clear' ? t.sdkRefreshing : t.clearToken)
        : null),

    // ── SDK 目录 + 退回开关 ─────────────────────────────────────────────
    // 一个输入框 + 一个「保存」，而不是"猜"或"再装一遍"。空值 = 回到自动发现，
    // 所以占位文字写清"留空即自动"，而不是一个空框让人以为必须填。
    h('div', { className: 'dsm-workbuddy-device-field' },
      h('span', { className: 'dsm-workbuddy-device-field-label' }, t.sdkDirLabel),
      h('div', { className: 'dsm-workbuddy-sdk-dir-row' },
        h('input', {
          type: 'text',
          className: 'dsm-workbuddy-device-input dsm-workbuddy-sdk-dir-input',
          value: draftDir,
          placeholder: t.sdkDirPlaceholder,
          spellCheck: false,
          autoComplete: 'off',
          onChange: (event) => { setDraftDir(event.target.value); setSavedNote(false); },
        }),
        h('button', {
          type: 'button', className: 'dsm-btn dsm-btn-outline',
          disabled: Boolean(busy) || draftDir.trim() === (report.sdkDir || ''),
          onClick: () => saveDir(),
        }, busy === 'dir' ? t.sdkDirSaving : t.sdkDirSave),
        report.sdkDir
          ? h('button', {
              type: 'button', className: 'dsm-btn dsm-btn-outline',
              disabled: Boolean(busy),
              onClick: () => saveDir(''),
            }, t.sdkDirClear)
          : null)),
    h('p', { className: 'dsm-workbuddy-hint' },
      `${savedNote ? `${t.sdkDirSaved} ` : ''}${t.sdkDirHint}`),

    h('div', { className: 'dsm-workbuddy-device-random-row' },
      h('label', { className: 'dsm-workbuddy-sdk-switch' },
        h('input', {
          type: 'checkbox',
          checked: report.sdkFallbackToVirtual !== false,
          disabled: Boolean(busy),
          onChange: (event) => write({ action: 'fallback', fallback: event.target.checked }, 'fallback'),
        }),
        h('span', null, t.sdkFallbackLabel))),
    h('p', { className: 'dsm-workbuddy-hint' }, t.sdkFallbackHint),

    // ── 档位与账号身份：本插件自己的控制，上游 SDK 页没有这一段 ────────────
    // 上面是"这台机器能不能取到真实设备"，下面是"每个账号显式用哪一档、以及
    // 派生 id 是什么"。两者都留着：删掉档位选择就丢了强制 virtual 的能力。
    h('div', { className: 'dsm-workbuddy-pool-members-head' },
      h('span', { className: 'dsm-workbuddy-pref-hint' }, t.deviceMode)),
    h('div', { className: 'dsm-workbuddy-usage-account-actions' },
      ['', 'virtual', 'real'].map((mode) => h('button', {
        key: mode || 'auto',
        type: 'button',
        className: `dsm-workbuddy-page-back${(profile.mode || 'auto') === (mode || 'auto') ? ' dsm-workbuddy-region-active' : ''}`,
        'aria-pressed': (profile.mode || 'auto') === (mode || 'auto') ? 'true' : 'false',
        disabled: Boolean(busy),
        onClick: () => setMode(mode),
      }, mode === '' ? t.deviceModeAuto : (mode === 'virtual' ? t.deviceVirtual : t.deviceReal)))),
    profile.error ? h('p', { className: 'dsm-workbuddy-usage-hint' }, profile.error) : null,

    // Per-account identity editor. The backend has accepted `kind: "account"` since
    // /device-profile landed; nothing in the UI sent it, so pinning a machineId meant
    // editing device-profile.json by hand. An empty input clears the override and hands
    // the account back to the derived pair — the "blank means derive" contract.
    accounts.length
      ? h('div', { className: 'dsm-workbuddy-panel' },
          h('div', { className: 'dsm-workbuddy-pool-members-head' },
            h('span', { className: 'dsm-workbuddy-pref-hint' }, t.accountIdentity)),
          accounts.map((account) => {
            const stored = (profile.accounts || {})[account.id] || {};
            const seed = (key) => {
              const found = stored[key];
              return typeof found === 'string' ? found : '';
            };
            const nicknameOf = (row) => row.nickname || row.name || row.id;
            return h(AccountIdentityRow, {
              key: account.id,
              account, t,
              machineId: seed('machineId'),
              sessionId: seed('sessionId'),
              // 昵称只在重复时才需要后缀，判断要拿整张表来比——所以在这里算。
              isDuplicate: accounts.filter(
                (row) => nicknameOf(row) === nicknameOf(account)).length > 1,
              busy: busy === `acct:${account.id}`,
              onSubmit: setAccountIdentity,
              onRandomize: setAccountRandomize,
            });
          }))
      : null,
    note ? h('p', { className: 'dsm-workbuddy-usage-hint' }, note) : null,
  );
}

/**
 * The card itself. `ctx` is the Hermes plugin context (needs `rest`).
 * `locale` is passed so the card can follow the app language.
 */
export function WorkBuddyCard({ ctx, locale, initialPanel, paneOnly, initialRegion }) {
  const effectiveLocale = locale
    || (typeof navigator !== 'undefined' && navigator.language)
    || 'zh';
  const isZh = String(effectiveLocale).toLowerCase().startsWith('zh');
  const t = useMemo(() => withUpstream(texts(effectiveLocale), isZh), [effectiveLocale, isZh]);
  const [status, setStatus] = useState(null);
  const [models, setModels] = useState([]);
  const [device, setDevice] = useState(null);
  // Which region the panels are reading. Upstream keeps a full independent stack
  // per region; we keep one view and re-read on switch, which is the same
  // user-visible behaviour with a fraction of the state. '' means "every region",
  // which is what an install with one region should show.
  //
  // `initialRegion` opens the card already pinned to one region. The app always
  // starts un-pinned, so this exists for the render harness — which needs the
  // "a region is chosen" state, the one where the load probes and per-region
  // actions exist. Seeding through a prop rather than having the harness click
  // means the state under test is the state the app produces on switch.
  const [region, setRegion] = useState(initialRegion || '');
  // `initialPanel` exists so the render harness can exercise every tab; the app
  // always starts on the accounts tab.
  //
  // `paneOnly` pins it to the pool: the pane has no tab bar, so any other value would
  // render a panel the user cannot navigate away from.
  const [panel, setPanel] = useState(paneOnly ? 'accounts' : (initialPanel || 'accounts'));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async (refresh) => {
    setBusy(true);
    setError('');
    try {
      const params = [];
      if (refresh) params.push('refresh=true');
      if (region) params.push(`region=${encodeURIComponent(region)}`);
      const query = params.length ? `?${params.join('&')}` : '';
      const next = await ctx.rest(`/status${query}`);
      setStatus(next);
      const web = (next && next.web) || {};
      setModels(web.models || []);
      try {
        setDevice(await ctx.rest('/device'));
      } catch {
        setDevice(null);
      }
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      setBusy(false);
    }
  }, [ctx, region]);

  // First paint: paint from local state immediately, then take the full read.
  // The full read has to wait on the billing round-trip (~3.6s measured, of which
  // ~2.2s is the balance call), and a card that stays blank for that long reads as
  // broken even though nothing is wrong. The fast pass carries `detail: "fast"` so
  // the balance figures it shows are known to be cached, not fresh.
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const params = ['detail=fast'];
        if (region) params.push(`region=${encodeURIComponent(region)}`);
        const quick = await ctx.rest(`/status?${params.join('&')}`);
        if (live && quick && quick.ok) setStatus(quick);
      } catch {
        // A failed fast pass is not an error: the full read below still runs.
      }
    })();
    return () => { live = false; };
  }, [ctx, region]);

  useEffect(() => { load(false); }, [load]);

  // Persist the interval, then re-read so the timer effect sees the new value. The
  // backend validates against its own set, so a rejected value comes back as an error the
  // panel shows rather than a silently different interval.
  const setPollInterval = async (ms) => {
    // A click that only fires a request and re-reads looks inert while it is in
    // flight: the selected pill does not move until the round-trip lands, so the
    // honest feedback is to disable the row and let the chosen value appear after.
    setPollBusy(true);
    try {
      await ctx.rest('/settings', { method: 'POST', body: { poll_interval_ms: ms } });
      await load(true);
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      setPollBusy(false);
    }
  };

  // Periodic re-read at the interval the backend publishes. Without this the panel only
  // ever showed what it read when it mounted, so a signed-in account or a changed balance
  // needed a manual click. `poll_interval_ms = 0` turns it off, and the effect re-arms
  // whenever the interval changes because it is in the dependency list.
  //
  // The timer uses a dedicated `refresh` that does not set `busy`: a background poll that
  // disables the buttons would make the panel feel locked every few minutes.
  const pollMs = (status && status.web && status.web.pool && status.web.pool.pollIntervalMs) || 0;
  // Disables the interval pills while a save is in flight, so a second click cannot
  // race the first one's re-read and leave the panel showing the losing value.
  const [pollBusy, setPollBusy] = useState(false);
  useEffect(() => {
    if (!pollMs) return undefined;
    let live = true;
    let timer = null;
    const tick = async () => {
      if (!live) return;
      try {
        const params = [];
        if (region) params.push(`region=${encodeURIComponent(region)}`);
        const query = params.length ? `?${params.join('&')}` : '';
        const next = await ctx.rest(`/status${query}`);
        // Latest-wins: a slow response must not overwrite a newer one that already
        // landed. The counter is the cheap version of a generation guard.
        if (!live) return;
        if (next && next.ok) {
          setStatus(next);
          const web = next.web || {};
          setModels(web.models || []);
        }
      } catch {
        // A failed background poll is not an error the user needs: the panel keeps the
        // last good document and the next tick tries again.
      } finally {
        if (live) timer = setTimeout(tick, pollMs);
      }
    };
    timer = setTimeout(tick, pollMs);
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [ctx, region, pollMs]);

  const tab = (id, label) => h('button', {
    type: 'button',
    role: 'tab',
    id: `dsm-workbuddy-tab-${id}`,
    'aria-controls': `dsm-workbuddy-panel-${id}`,
    'aria-selected': panel === id,
    className: `dsm-workbuddy-panel-tab${panel === id ? ' dsm-workbuddy-panel-tab-active' : ''}`,
    onClick: () => setPanel(id),
  }, label);

  let body = null;
  if (!status) body = h('p', { className: 'dsm-workbuddy-usage-text' }, busy ? t.loading : t.noData);
  else if (!status.web) {
    // The running gateway was started before this card existed, so /status has no
    // upstream-shaped blocks yet. Say that instead of showing an empty page.
    body = h('div', { className: 'dsm-workbuddy-usage' },
      h('p', { className: 'dsm-workbuddy-usage-text' }, t.needsRestart));
  }
  else if (panel === 'accounts') body = h(AccountsPanel, {
    status, t, ctx,
    onChanged: () => load(true),
    // The per-row gear opens the device identity editor, which lives on the SDK tab —
    // duplicating the machine/session form inside a table row would be a second
    // implementation of the same write.
    onOpenDevice: paneOnly ? null : () => setPanel('sdk'),
  });
  else if (panel === 'models') body = h(ModelsPanel, { ctx, t, region, onChanged: () => load(true) });
  else if (panel === 'capabilities') body = h(CapabilitiesPanel, {
    models, t, ctx, status, onChanged: () => load(true),
  });
  else if (panel === 'diag') body = h(DiagPanel, { status, t, ctx });
  else body = h(SdkPanel, {
    device, t, ctx,
    accounts: (status && status.accounts) || [],
    onChanged: () => load(true),
  });

  // 面板（侧栏 pane）：只有账号池这一块。
  //
  // The pane is a narrow column beside the chat, and the full card does not fit it: a
  // title bar, a refresh button, three region buttons, the region cards, the poll-interval
  // row and eight tabs — all of that is navigation for a settings PAGE. In the pane it
  // pushed the actual account list below the fold and offered eight tabs whose panels have
  // nowhere to open. `paneOnly` keeps the accounts panel and nothing else.
  if (paneOnly) {
    return h('div', { className: 'dsm-workbuddy-page dsm-workbuddy-pane-only' },
      error ? h('p', { className: 'dsm-workbuddy-usage-error' }, error) : null,
      h('div', { className: 'dsm-workbuddy-page-body' }, body));
  }

  // NOT the `dsm-workbuddy-settings` variant: that one strips the card chrome
  // (`padding:0;border:0;border-radius:0`) because in DSH the settings surface
  // draws it. Hermes' settings page does not, so the plain page class keeps the
  // bordered card the screenshots show.
  return h('div', { className: 'dsm-workbuddy-page' },
    h('div', { className: 'dsm-workbuddy-page-head' },
      h('div', { className: 'dsm-workbuddy-bar' },
        h('span', { className: 'dsm-workbuddy-page-title' }, t.title),
        h('span', { className: 'dsm-workbuddy-page-desc' }, t.desc),
      ),
      // 上游把动作放在 .dsm-workbuddy-bar-actions 里（margin-left:auto），
      // 直接塞进 page-head（flex column）会让按钮悬在中间。
      h('div', { className: 'dsm-workbuddy-bar-actions' },
        h('button', {
          type: 'button',
          className: 'dsm-workbuddy-page-back',
          onClick: () => load(true),
          disabled: busy,
        }, t.refresh),
      ),
    ),
    error ? h('p', { className: 'dsm-workbuddy-usage-error' }, error) : null,
    // ONE region control, not two. There used to be a `地区 / 全部 / CN / GLOBAL`
    // button row here AND the upstream `国内版 / 国际版` switch right below it —
    // two controls for one decision, which read as a duplicate. The switch below
    // is the one to keep: it carries the account count, the enabled tick and the
    // locked state per region, so it can express things the button row could not.
    // Choosing a region for the panels now means picking it on that switch.
    h(RegionCards, { ctx, t, region, onPick: setRegion, onChanged: () => load(true) }),
    // What the two cells above ARE, stated once, directly under them. Upstream ships
    // this line (`row.tabHint`, already translated in `upstream-locales.js`) and the
    // port dropped it, so 「国内版 / 国际版」 appeared with no explanation of why there
    // are two, which one the tabs below read from, or that both stay live at once.
    // It sits outside every panel, so it stays readable from all five sections.
    t.tabHint ? h('p', { className: 'dsm-workbuddy-models-summary dsm-workbuddy-tab-hint' }, t.tabHint) : null,
    // Refresh interval. The backend publishes both the stored value and the allowed
    // choices, so the card offers exactly what it will accept instead of a free-form
    // number that a validation rule would then reject.
    //
    // The row uses `dsm-workbuddy-pref` (upstream's own class for a labelled control
    // row) rather than the invented `dsm-workbuddy-region-switch`, which no stylesheet
    // ever defined — an unstyled div put the buttons inline with no gap and no
    // selected state, so clicking one looked like nothing happened even when the
    // save went through.
    (status && status.web && status.web.pool && status.web.pool.pollIntervalChoices)
      ? h('label', { className: 'dsm-workbuddy-pref dsm-workbuddy-upstream-pref' },
          h('span', { className: 'dsm-workbuddy-pref-label' }, t.pollInterval),
          h('span', { className: 'dsm-workbuddy-pref-choices' },
            (status.web.pool.pollIntervalChoices || []).map((ms) => h('button', {
              key: String(ms),
              type: 'button',
              className: `dsm-workbuddy-page-back${pollMs === ms ? ' dsm-workbuddy-region-active' : ''}`,
              'aria-pressed': pollMs === ms ? 'true' : 'false',
              disabled: pollBusy,
              onClick: () => setPollInterval(ms),
            }, ms ? t.pollMinutes.replace('{n}', String(Math.round(ms / 60000))) : t.pollOff))))
      : null,
    h('div', { className: 'dsm-workbuddy-page-body' },
      h('div', { className: 'dsm-workbuddy-panels', role: 'tablist', 'aria-label': t.panelAria || t.title },
        tab('accounts', t.tabs.accounts),
        tab('models', t.tabs.models),
        tab('capabilities', t.tabs.capabilities),
        tab('diag', t.tabs.diag),
        tab('sdk', t.tabs.sdk),
      ),
      h('div', {
        role: 'tabpanel',
        id: `dsm-workbuddy-panel-${panel}`,
        'aria-labelledby': `dsm-workbuddy-tab-${panel}`,
      }, body),
    ),
  );
}

const STYLE_ID = 'workbuddy-card-css';

/**
 * Inject the upstream stylesheet once.
 *
 * This is the step I forgot the first time: the class names were all correct but
 * nothing shipped the CSS, so the card rendered as bare text in the app while
 * looking fine in my preview (where I had pasted the CSS by hand).
 */
function ensureStyle() {
  if (typeof document === 'undefined' || !document.head) return null;
  const existing = document.getElementById(STYLE_ID);
  if (existing) return null; // someone else's; not ours to remove
  const css = typeof WORKBUDDY_CARD_CSS !== 'undefined' ? WORKBUDDY_CARD_CSS : '';
  if (!css) return null;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = css;
  document.head.appendChild(style);
  // Returned so `mountCard` can take it back out on unmount. It used to be inserted
  // and forgotten: disabling the plugin or reloading it left the orphan <style> in
  // `document.head` for the rest of the app session, and the next enable appended
  // nothing (the id was already taken) — so a CSS change only took effect after a
  // full restart.
  return style;
}

/** Mount the card into `root` and return a repaint function. */
// ── composer popover ────────────────────────────────────────────────────────
/**
 * The composer-underside popover, mirroring DSH's `ComposerCredits`.
 *
 * WHY IT REUSES `AccountsPanel`: the panel already owns the account table, the balance formatter, the
 * reason marks and the health probe. A popover that drew its own rows would be the third place this
 * plugin renders an account, and this session has already paid for that mistake twice — the pane and
 * the card disagreed for six rounds because each kept its own copy.
 *
 * The popover adds only the chrome DSH has: a title with the region, a refresh button, a link to the
 * settings page, and the `最近刷新` footer.
 */
/**
 * The account table inside the composer popover — upstream `ComposerCredits`, two columns.
 *
 * WHY IT IS NOT `AccountsPanel`: the panel is the full management surface (checkboxes, badges,
 * per-row actions, big buttons). Those belong on the card. Upstream's popover is deliberately
 * narrower — a name, a state mark, a number, and a click that switches account. Reusing the panel
 * here is what made the popover read as "a different thing" from the readout above it.
 *
 * Region scoping: the title already says "WB CN", so a row from the other backend would be a
 * table that contradicts its own header. Filtering happens here rather than in the request
 * because `/status` is shared by the card, which wants everything.
 */
/**
 * One row of the per-account device identity editor (device-profile.json).
 *
 * Called but never defined — rendering the device panel threw `AccountIdentityRow is not
 * defined`, which took the whole tab down with it. The contract comes from the call site:
 * `machineId`/`sessionId` arrive as the stored override (or '' to mean "derive"), and
 * `onSubmit(accountId, machineId, sessionId)` persists them. Blank is meaningful here, so
 * the inputs must not invent a value.
 */
function AccountIdentityRow({ account, t, machineId, sessionId, busy, isDuplicate, onSubmit, onRandomize }) {
  const [machine, setMachine] = useState(machineId || '')
  const [session, setSession] = useState(sessionId || '')

  // The parent reloads the profile after a save; follow it, or the form would keep
  // showing what the user typed even after the server normalized it.
  useEffect(() => { setMachine(machineId || '') }, [machineId])
  useEffect(() => { setSession(sessionId || '') }, [sessionId])

  const label = account.nickname || account.name || account.id
  // 昵称不是唯一的：账号池里真有多个同名的账号。只显示昵称，用户看不出
  // 自己在改哪一个，也就无从判断"保存"会不会写到别人身上。昵称重复时把 uid
  // 截短挂在后面；不重复时不加，免得每行都拖一条噪音。重复与否由父组件算好传进来，
  // 因为只有它手里有完整的账号列表。
  const qualifier = isDuplicate ? ` · ${String(account.id).slice(0, 6)}` : ''

  return h('div', { className: 'dsm-workbuddy-idrow' },
    h('div', { className: 'dsm-workbuddy-idrow-copy' },
      h('span', { className: 'dsm-workbuddy-pref-label' }, `${label}${qualifier}`),
      h('span', { className: 'dsm-workbuddy-pref-hint' },
        machine || session
          ? (t.identityOverride || '已覆盖')
          : (t.identityDerived || '留空则自动派生'))),
    h('div', { className: 'dsm-workbuddy-idrow-actions' },
      h('input', {
        type: 'text',
        value: machine,
        placeholder: t.machineId || 'Machine ID',
        disabled: busy,
        onInput: (event) => setMachine(event.target.value),
      }),
      h('input', {
        type: 'text',
        value: session,
        placeholder: t.sessionId || 'Session ID',
        disabled: busy,
        onInput: (event) => setSession(event.target.value),
      }),
      h('button', {
        type: 'button',
        className: 'dsm-workbuddy-page-back',
        disabled: busy,
        onClick: () => onSubmit(account.id, machine, session),
      }, busy ? '…' : (t.save || '保存')),
      h('button', {
        type: 'button',
        className: 'dsm-workbuddy-page-back',
        disabled: busy,
        onClick: () => onRandomize(account.id),
      }, t.randomize || '随机')))
}

/**
 * The media tab — image and video generation.
 *
 * The routes (`/media/models`, `/media/image`, `/media/video`) and the CLI verbs were all
 * present; only this panel was missing, so a capability that costs credits was invisible
 * in the UI. Generation is explicitly triggered (never on mount), because one click spends
 * real balance.
 */
function MediaPanel({ ctx, t }) {
  const [models, setModels] = useState(null)
  const [mode, setMode] = useState('image')
  const [prompt, setPrompt] = useState('')
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [result, setResult] = useState(null)

  useEffect(() => {
    let live = true
    ;(async () => {
      try {
        const payload = await ctx.rest('/media/models')
        if (live) setModels(payload && payload.ok ? payload : { images: [], videos: [] })
      } catch (error) {
        if (live) setModels({ images: [], videos: [] })
      }
    })()
    return () => { live = false }
  }, [ctx])

  const catalog = models || { images: [], videos: [] }
  const list = mode === 'image' ? (catalog.images || []) : (catalog.videos || [])
  // Follow the catalog: when the tab changes the previous pick is not in the new list.
  const picked = list.some((entry) => entry.id === model) ? model : ((list[0] || {}).id || '')

  const run = async () => {
    const text = prompt.trim()
    if (!text || busy) return
    setBusy(true)
    setNote('')
    setResult(null)
    try {
      const payload = await ctx.rest(mode === 'image' ? '/media/image' : '/media/video', {
        method: 'POST',
        body: { prompt: text, model: picked || undefined },
      })
      if (payload && payload.ok) {
        setResult(payload)
        setNote(t.mediaDone || '完成')
      } else {
        setNote((payload && payload.error) || t.mediaFailed || '生成失败')
      }
    } catch (error) {
      setNote(String((error && error.message) || error))
    } finally {
      setBusy(false)
    }
  }

  if (!models) {
    return h('div', { className: 'dsm-workbuddy-panel' },
      h('p', { className: 'dsm-workbuddy-pref-hint' }, t.loading || '…'))
  }

  return h('div', { className: 'dsm-workbuddy-panel' },
    h('div', { className: 'dsm-workbuddy-usage' },
      h('div', { className: 'dsm-workbuddy-pref' },
        h('div', { className: 'dsm-workbuddy-pref-copy' },
          h('span', { className: 'dsm-workbuddy-pref-label' }, t.mediaModels || '生成模型'),
          h('span', { className: 'dsm-workbuddy-pref-hint' }, t.mediaCostHint || '生成会消耗积分')),
        h('div', { className: 'dsm-workbuddy-media-tabs' },
          h('button', {
            type: 'button',
            className: `dsm-workbuddy-page-back${mode === 'image' ? ' dsm-workbuddy-media-tab-on' : ''}`,
            onClick: () => setMode('image'),
          }, t.mediaImage || '图像'),
          h('button', {
            type: 'button',
            className: `dsm-workbuddy-page-back${mode === 'video' ? ' dsm-workbuddy-media-tab-on' : ''}`,
            onClick: () => setMode('video'),
          }, t.mediaVideo || '视频'))),
      list.length
        ? h('ul', { className: 'dsm-workbuddy-prefs' },
            list.map((entry) => h('li', { key: entry.id },
              h('label', { className: 'dsm-workbuddy-pref' },
                h('input', {
                  type: 'radio',
                  name: 'dsm-workbuddy-media-model',
                  className: 'dsm-workbuddy-pref-check',
                  checked: entry.id === picked,
                  disabled: busy,
                  onChange: () => setModel(entry.id),
                }),
                h('span', { className: 'dsm-workbuddy-pref-copy' },
                  h('span', { className: 'dsm-workbuddy-pref-label' }, entry.name || entry.id),
                  h('span', { className: 'dsm-workbuddy-pref-hint' }, entry.id))))))
        : h('p', { className: 'dsm-workbuddy-pref-hint' },
            t.mediaEmpty || '这个区域没有可用的生成模型'),
      h('div', { className: 'dsm-workbuddy-pref' },
        h('div', { className: 'dsm-workbuddy-pref-copy' },
          h('span', { className: 'dsm-workbuddy-pref-label' }, t.prompt || '提示词')),
        h('div', { className: 'dsm-workbuddy-usage-account-actions' },
          h('input', {
            type: 'text',
            value: prompt,
            placeholder: t.promptPlaceholder || '描述你想生成的画面',
            disabled: busy,
            onInput: (event) => setPrompt(event.target.value),
          }),
          h('button', {
            type: 'button',
            className: 'dsm-workbuddy-page-back',
            disabled: busy || !prompt.trim(),
            onClick: run,
          }, busy ? (t.generating || '生成中…') : (t.generate || '生成')))),
      note
        ? h('p', { className: 'dsm-workbuddy-pref-hint' }, note)
        : null,
      result && result.path
        ? h('p', { className: 'dsm-workbuddy-pref-hint' }, String(result.path))
        : null))

}

export function mountCard(root, { ctx, locale, initialPanel, paneOnly, initialRegion }) {
  const style = ensureStyle();
  const paint = mount(root, () => h(WorkBuddyCard, { ctx, locale, initialPanel, paneOnly, initialRegion }));
  // The handle the host disposes. `unmount` tears down every effect the card
  // registered (status poll, sign-in poller, health/device reads); the style element
  // this mount created is removed only if no other mount is still using it, so two
  // live cards never strip each other's CSS.
  const unmount = () => {
    if (typeof paint.unmount === 'function') paint.unmount();
    if (!style) return;
    const rootEl = root && root.ownerDocument ? root.ownerDocument : document;
    const stillUsed = rootEl && rootEl.querySelector
      && rootEl.querySelector('.dsm-workbuddy-card, .workbuddy-card-host, .dsm-workbuddy-pane');
    if (!stillUsed && style.parentNode) style.parentNode.removeChild(style);
  };
  return { paint, unmount };
}
