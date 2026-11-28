/**
 * Hermes WorkBuddy Connect — desktop half.
 *
 * Status-bar credit capsule + a WorkBuddy pane (accounts, check-in, models with
 * per-model vision toggles). All data comes from the plugin's own backend
 * (`dashboard/plugin_api.py` → `/api/plugins/hermes-workbuddy-connect/`) through
 * `ctx.rest`; the renderer never talks to the loopback bridge itself.
 *
 * Disk plugin rules: no JSX (loaded uncompiled), and only `@hermes/plugin-sdk`,
 * `react`, `react/jsx-runtime` are importable.
 */
import {
  Badge,
  Button,
  GlyphSpinner,
  PALETTE_AREA,
  PANES_AREA,
  Popover,
  PopoverContent,
  PopoverTrigger,
  STATUSBAR_AREAS,
  StatusDot,
  Switch,
  Tip,
  haptic,
  host,
  icons,
  queryClient,
  useMutation,
  usePluginI18n,
  useQuery
} from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'hermes-workbuddy-connect'

/**
 * Hosts the ported WorkBuddy card (desktop/ui/card.js) inside a React page.
 *
 * The card is plain DOM rendered by our own tiny hooks runtime, because the
 * desktop half has no react-dom. `WORKBUDDY_CARD_UI` is injected by the sync
 * script when it bundles desktop/ui/*.js into this file; in the repo copy the
 * symbol is absent, so the extra page simply is not registered.
 */
function WorkBuddyCardHost({ ctx, locale, initialPanel, paneOnly }) {
  const ref = useRef(null)
  useEffect(() => {
    if (!ref.current) return
    if (typeof WORKBUDDY_CARD_UI === 'undefined') return
    // `initialPanel` only chooses where the card OPENS. The card owns its tab state from then on, so
    // a sub-page is a door into it, never a second implementation of it.
    //
    // `paneOnly` renders just the account pool: the side pane has no room for the card's
    // title bar, region switch or tab strip, and owning tabs there would be offering
    // navigation with nowhere to go.
    //
    // The handle MUST be disposed. `mountCard` returns `{ paint, unmount }`, and
    // `unmount` runs every effect cleanup the card registered — the status poll
    // timer, the sign-in job poller, the health/device reads — and drops the style
    // element. Without this the effect returned undefined, so closing the settings
    // page left the card's timers firing against a detached root for as long as the
    // app ran, and reopening the page mounted a SECOND one on top of the first.
    const mounted = WORKBUDDY_CARD_UI.mountCard(ref.current, { ctx, locale, initialPanel, paneOnly })
    return () => {
      if (mounted && typeof mounted.unmount === 'function') mounted.unmount()
    }
  }, [ctx, locale, initialPanel, paneOnly])
  return jsx('div', { ref, className: 'workbuddy-card-host' })
}

const EN = {
  currentMark: 'selected',
  // Exclusion codes and recovery buckets. Mirrored from card.js so the pane and the card
  // describe one account the same way.
  exclusions: {
    'credential-invalid': 'Credential invalid',
    'rate-limited': 'Rate limited',
    'model-cooldown': 'Model cooling down',
    'awaiting-retry': 'Waiting to retry',
    'status-invalid': 'Invalid state',
    'refused': 'Last request refused',
  },
  recovers: {
    imminent: 'any moment now',
    minutes: 'in about {count} min',
    hours: 'in about {count} h',
    days: 'in about {count} d',
  },
  title: 'WorkBuddy',
  credits: 'Check-in credits',
  streak: 'streak',
  days: 'd',
  checkedIn: 'Checked in today',
  notCheckedIn: 'Not checked in',
  checkin: 'Check in',
  lastRefresh: 'Updated',
  creditsTitle: 'WB CN Credits',
  settingsBtn: 'Settings',
  checking: 'Checking in…',
  accounts: 'Accounts',
  noAccounts: 'No accounts yet',
  switchTo: 'Switch to',
  active: 'Active',
  settings: 'Service settings',
  autoSwitch: 'Failover on 429',
  autoCheckin: 'Daily auto check-in',
  models: 'Models',
  noModels: 'No models — is the service running?',
  visionOn: 'Image input on — click to disable',
  visionOff: 'Image input off — click to enable',
  bridge: 'Service',
  running: 'Running',
  stopped: 'Not running',
  start: 'Start',
  stop: 'Stop',
  restart: 'Restart',
  backend: 'Backend',
  uptime: 'Uptime',
  diagnostics: 'Diagnostics',
  error: 'Could not read WorkBuddy state',
  openPane: 'WorkBuddy pane',
  refresh: 'Refresh',
  refreshing: 'Refreshing…',
  creditsUnit: 'credits',
  balanceUnit: 'credits left',
  allAccounts: 'All accounts',
  checkinPoints: 'Check-in points',
  addAccount: 'Add account',
  remove: 'Remove account',
  confirmDelete: 'Click again to remove',
  confirmHide: 'Click again to hide',
  domestic: 'Domestic (CN)',
  globalLabel: 'Global',
  loginStart: 'Start sign-in',
  loginWaiting: 'Waiting for sign-in…',
  openLink: 'Open link',
  copyLink: 'Copy link',
  loginHint: 'Open the link and sign in — this closes itself once the account is added.',
  cancel: 'Cancel',
  removed: 'Account removed',
  removeFailed: 'Could not remove account',
  added: 'Account added',
  cooldown: 'Cooldown after a 429',
  test: 'Test',
  testing: 'Testing…',
  testOk: 'Works now',
  testRetry: 'after this',
  testNoEta: 'upstream gave no time',
  roster: 'app catalog',
  cooldownUnit: 's',
  throttled: 'throttled',
  pool: 'Account pool',
  poolSwitch: 'Pool on',
  poolOrder: 'Order',
  orderAvailable: 'Available first',
  orderExpiring: 'Spend expiring first',
  orderCredits: 'Highest balance first',
  orderNewest: 'Newest login first',
  batchCheckin: 'Check in all',
  batchProbe: 'Test all',
  memberHint: 'Checked = member (its credits get spent)',
  creditsShort: 'credits',
  currentAccount: 'active',
  enterprise: 'Enterprise',
  enterpriseBlocked: 'Enterprise members have no check-in or benefit write permission (upstream 10001)',
  hideAccount: 'Hide (keeps credential)',
  hideHint: 'Hiding only removes the account from this plugin’s view: the credential is kept and the desktop app’s own sign-in is unaffected.',
  restore: 'Restore',
  hiddenTitle: 'Hidden accounts',
  probeConfirmTitle: 'Confirm batch test',
  probeWarn: 'A batch test spends real credits: one real request per account.',
  probeModel: 'Model',
  probeStart: 'Run test',
  stChecked: 'checked in',
  stAlready: 'already',
  stFailed: 'failed',
  stSkipped: 'skipped',
  benefits: 'Benefits',
  claim: 'Claim',
  claimed: 'Claimed',
  expired: 'Expired',
  urgent: 'expires within 3 days',
  claimActiveOnly: 'Claiming applies to the active account — switch to it first',
  noBenefits: 'Nothing to claim',
  modelSettings: 'Per-model settings',
  modelSettingsHint: 'Expand to set the context budget, default tier, image input and the off tier.',
  expand: 'Expand',
  collapse: 'Collapse',
  ctxBudget: 'Context budget',
  ctxEmpty: 'empty = no override',
  ctxTruncated: 'above the model ceiling',
  reasoningDefault: 'Default tier',
  reasoningNone: 'model declares no tiers',
  verified: 'verified',
  unverified: 'unverified',
  unverifiedHint: 'unverified: enabling it does not guarantee images work',
  offTier: 'off tier',
  offRefused: 'upstream refuses the off tier here (11133) and breaks /compact with it',
  save: 'Save',
  resetDefaults: 'Reset',
  saved: 'Saved',
  resetDone: 'Defaults restored',
  busyTitle: 'Load',
  busyIdle: 'idle',
  busyNormal: 'moderate',
  busyBusy: 'busy',
  discount: 'promo price',
  pollInterval: 'Poll interval',
  minutes: 'min',
  importExport: 'Import / export',
  exportAccounts: 'Export account list',
  exportHint: 'Masked JSON: id, nickname, region and backend only — never a token or any credential.',
  importAccounts: 'Import list',
  importHint: 'Import only validates and previews; no credential is ever carried.',
  importPreview: 'Preview',
  importConfirm: 'Confirm',
  importBadRegion: 'region not recognised (domestic / global only)',
  importMissing: 'not on this machine',
  importPresent: 'already present',
  importNoCredentials: 'Import writes no account and no credential; sign a missing one in with “Add account”.',
  loadFailed: 'could not load'
}

const ZH = {
  currentMark: '当前选用',
  exclusions: {
    'credential-invalid': '凭据失效',
    'rate-limited': '被限流',
    'model-cooldown': '模型冷却中',
    'awaiting-retry': '等待重试',
    'status-invalid': '状态无效',
    'refused': '最近请求被拒',
  },
  recovers: {
    imminent: '随时恢复',
    minutes: '约 {count} 分钟后恢复',
    hours: '约 {count} 小时后恢复',
    days: '约 {count} 天后恢复',
  },
  ...EN,
  title: 'WorkBuddy',
  credits: '签到积分',
  streak: '连续',
  days: '天',
  checkedIn: '今日已签到',
  notCheckedIn: '今日未签到',
  checkin: '立即签到',
  lastRefresh: '最近刷新',
  creditsTitle: 'WB CN 积分',
  settingsBtn: '设置',
  checking: '签到中…',
  accounts: '账号',
  noAccounts: '还没有账号',
  switchTo: '切换到',
  active: '当前',
  settings: '服务设置',
  autoSwitch: '限流自动换号',
  autoCheckin: '每日自动签到',
  models: '模型',
  noModels: '没有模型 —— 服务是否在运行？',
  visionOn: '图片输入已开启 —— 点击关闭',
  visionOff: '图片输入已关闭 —— 点击开启',
  bridge: '服务',
  running: '运行中',
  stopped: '未运行',
  start: '启动',
  stop: '停止',
  restart: '重启',
  backend: '后端',
  uptime: '运行',
  diagnostics: '诊断',
  error: '读取 WorkBuddy 状态失败',
  openPane: 'WorkBuddy 面板',
  refresh: '刷新',
  refreshing: '刷新中…',
  creditsUnit: '积分',
  balanceUnit: '剩余积分',
  allAccounts: '全部账号合计',
  checkinPoints: '签到积分',
  addAccount: '添加账号',
  remove: '移除账号',
  confirmDelete: '再点一次移除',
  confirmHide: '再点一次隐藏',
  domestic: '国内版',
  globalLabel: '国际版',
  loginStart: '开始登录',
  loginWaiting: '等待登录…',
  openLink: '打开链接',
  copyLink: '复制链接',
  loginHint: '打开链接完成登录，账号加进来后这里会自动收起。',
  cancel: '取消',
  removed: '账号已移除',
  removeFailed: '移除失败',
  added: '账号已添加',
  cooldown: '限流冷却时长',
  test: '测试',
  testing: '测试中…',
  testOk: '此刻可用',
  testRetry: '之后可再用',
  testNoEta: '上游没给恢复时间',
  roster: 'app 目录',
  cooldownUnit: '秒',
  throttled: '限流中',
  pool: '账号池',
  poolSwitch: '账号池总开关',
  poolOrder: '排序',
  orderAvailable: '可用优先',
  orderExpiring: '快过期先花',
  orderCredits: '积分高优先',
  orderNewest: '新登录优先',
  batchCheckin: '批量签到',
  batchProbe: '批量测试',
  memberHint: '勾选 = 作为成员花积分',
  creditsShort: '积分',
  currentAccount: '当前账号',
  enterprise: '企业版',
  enterpriseBlocked: '企业版成员没有签到/福利写权限（上游 10001）',
  hideAccount: '隐藏（不删凭据）',
  hideHint: '「从本插件隐藏」只把账号从本插件的视图里移除：不删凭据，桌面 App 的登录不受影响。',
  restore: '恢复',
  hiddenTitle: '已隐藏的账号',
  probeConfirmTitle: '确认批量测试',
  probeWarn: '批量测试会真实消耗积分：每个账号各发一次真实请求。',
  probeModel: '测试模型',
  probeStart: '确认测试',
  stChecked: '已签到',
  stAlready: '已签过',
  stFailed: '失败',
  stSkipped: '跳过',
  benefits: '福利领取',
  claim: '领取',
  claimed: '已领取',
  expired: '已过期',
  urgent: '3 天内过期',
  claimActiveOnly: '领取只作用于当前账号，先切换到该账号',
  noBenefits: '没有可领取的活动',
  modelSettings: '逐模型设置',
  modelSettingsHint: '展开可设置上下文预算、默认推理档、图片输入与 off 档。',
  expand: '展开',
  collapse: '收起',
  ctxBudget: '上下文预算',
  ctxEmpty: '留空 = 不覆盖',
  ctxTruncated: '超过模型自身上限，保存后会被截断到',
  reasoningDefault: '默认推理档',
  reasoningNone: '该模型未声明档位',
  verified: '已核验',
  unverified: '未核验',
  unverifiedHint: '未核验：开了也不保证能看图',
  offTier: 'off 档',
  offRefused: '上游对该模型拒绝 off 档（11133），且会让 /compact 连带失败',
  save: '保存',
  resetDefaults: '恢复默认',
  saved: '已保存',
  resetDone: '已恢复默认',
  busyTitle: '繁忙度',
  busyIdle: '空闲',
  busyNormal: '一般',
  busyBusy: '繁忙',
  discount: '折后价',
  pollInterval: '轮询间隔',
  minutes: '分钟',
  importExport: '导入 / 导出',
  exportAccounts: '导出账号清单',
  exportHint: '导出为脱敏 JSON：只含 id、昵称、区域、后端，绝不含 token 或任何凭据。',
  importAccounts: '导入清单',
  importHint: '导入只做校验和预览，不会带任何凭据。',
  importPreview: '预览',
  importConfirm: '确认导入',
  importBadRegion: '区域无法识别（只接受 domestic / global）',
  importMissing: '本地没有这个账号',
  importPresent: '本地已存在',
  importNoCredentials: '导入不会写入任何账号或凭据；本地缺失的账号请用「添加账号」重新登录。',
  loadFailed: '读取失败'
}

const ZH_HANT = {
  ...ZH,
  credits: '簽到積分',
  checkedIn: '今日已簽到',
  notCheckedIn: '今日未簽到',
  checkin: '立即簽到',
  lastRefresh: '最近刷新',
  refresh: '重新整理',
  refreshing: '重新整理中…',
  creditsTitle: 'WB CN 積分',
  settingsBtn: '設定',
  accounts: '帳號',
  switchTo: '切換到',
  active: '目前',
  settings: '服務設定',
  autoSwitch: '限流自動換號',
  autoCheckin: '每日自動簽到',
  models: '模型',
  visionOn: '圖片輸入已開啟 —— 點擊關閉',
  visionOff: '圖片輸入已關閉 —— 點擊開啟',
  running: '執行中',
  stopped: '未執行',
  restart: '重新啟動',
  diagnostics: '診斷',
  error: '讀取 WorkBuddy 狀態失敗'
}

const CSS = `
.hwb-chip{display:flex;align-items:center;gap:5px;height:100%;padding:0 6px;font-size:.6875rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;cursor:pointer;background:none;border:0}
.hwb-chip:hover{color:var(--ui-text-secondary)}
.hwb-chip[data-alert=true]{color:var(--ui-warning,#d19a66)}
.hwb-chip-amount{font-weight:600;color:var(--ui-text-secondary)}
.hwb-panel{width:326px;max-width:calc(100vw - 24px)}
.hwb-section{padding:8px 10px 6px;min-width:0}
.hwb-section+.hwb-section{border-top:1px solid var(--ui-stroke-secondary)}
.hwb-head{display:flex;align-items:center;gap:6px;font-size:11px;line-height:16px;color:var(--ui-text-tertiary);text-transform:none;margin-bottom:4px}
.hwb-head-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-muted{color:var(--ui-text-tertiary);font-size:11px;line-height:16px}
.hwb-strong{color:var(--ui-text-primary);font-weight:600;font-variant-numeric:tabular-nums}
/* Account table — the shape DSH's composer popover uses.
   DSH stacks the name and its reason in ONE column (its panel-who cell is flex-direction:column)
   precisely because side by side the reason squeezes the numeric column. A single-line flex row
   cannot express that, which is why this list is a table now. */
.hwb-table{width:100%;border-collapse:collapse;font-size:12px;line-height:18px}
.hwb-table thead th{padding:0 0 6px;font-weight:500;text-align:left;font-size:11px;
  color:var(--ui-text-quaternary);border-bottom:1px solid var(--ui-stroke-secondary)}
.hwb-table thead th.hwb-num{padding-right:0}
.hwb-table tbody th{padding:0;font-weight:400;text-align:left;vertical-align:middle}
.hwb-table tbody td{padding:5px 0;vertical-align:middle}
.hwb-table tbody tr[data-current=true] td{font-weight:600}
.hwb-who{display:flex;flex-direction:column;min-width:0;gap:1px}
.hwb-who-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-who-mark{font-size:11px;line-height:15px}
.hwb-who-mark[data-tone=current]{color:var(--ui-accent)}
.hwb-who-mark[data-tone=warn]{color:var(--ui-warning,#c98a1b)}
.hwb-num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.hwb-switch{appearance:none;display:flex;align-items:center;gap:7px;width:100%;
  padding:4px 6px;margin-left:-6px;border:0;border-radius:6px;background:transparent;
  color:inherit;font:inherit;font-size:12px;text-align:left;cursor:pointer;
  white-space:nowrap;overflow:hidden}
.hwb-switch:hover{background:var(--chrome-action-hover)}
.hwb-row{display:flex;align-items:center;gap:6px;height:24px;padding:0 4px;border-radius:4px;min-width:0;text-align:left;width:100%;background:none;border:0;color:var(--ui-text-primary);font-size:12px;cursor:pointer}
.hwb-row:hover{background:var(--chrome-action-hover)}
.hwb-row[data-active=true]{color:var(--ui-accent)}
.hwb-row-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-row-tag{flex-shrink:0;font-size:10px;color:var(--ui-text-quaternary)}
.hwb-row-balance{flex-shrink:0;font-size:11px;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hwb-row-x{flex-shrink:0;width:18px;height:18px;display:inline-flex;align-items:center;justify-content:center;border:0;background:transparent;color:var(--ui-text-quaternary);cursor:pointer;border-radius:4px;font-size:12px;line-height:1}
.hwb-row-x:hover{color:var(--ui-text-primary);background:var(--ui-fill-secondary)}
.hwb-row-x[data-confirm="true"]{color:var(--ui-text-primary);background:var(--ui-fill-secondary)}
.hwb-add{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:6px 8px}
.hwb-login{display:flex;flex-direction:column;gap:6px;margin:6px 8px;padding:8px;border-radius:6px;background:var(--ui-fill-secondary)}
.hwb-login-url{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:10px;line-height:14px;word-break:break-all;color:var(--ui-text-secondary);user-select:all}
.hwb-toggle{display:flex;align-items:center;gap:8px;height:26px;font-size:12px;color:var(--ui-text-secondary)}
.hwb-toggle>span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-err{padding:8px 10px;font-size:11px;line-height:16px;color:var(--ui-text-secondary)}
.hwb-foot{display:flex;align-items:center;gap:4px;padding:6px 8px;border-top:1px solid var(--ui-stroke-secondary)}
.hwb-foot-spacer{flex:1}
.hwb-stamp{padding:0 8px 6px;font-size:.6875rem;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hwb-popover-head{display:flex;align-items:center;gap:2px;padding:7px 8px;border-bottom:1px solid var(--ui-stroke-secondary)}
.hwb-popover-title{font-size:.75rem;font-weight:600;color:var(--ui-text-primary)}
.hwb-pane{display:flex;flex-direction:column;height:100%;min-height:0;font-size:12px;color:var(--ui-text-primary)}
.hwb-pane-head{display:flex;align-items:center;gap:6px;padding:8px 10px;border-bottom:1px solid var(--ui-stroke-secondary);min-width:0}
.hwb-pane-head-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}
.hwb-pane-body{flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain}
.hwb-models{width:100%;border-collapse:collapse;font-size:11px}
.hwb-models th{position:sticky;top:0;background:inherit;text-align:left;font-weight:500;color:var(--ui-text-tertiary);padding:4px 6px;border-bottom:1px solid var(--ui-stroke-secondary);white-space:nowrap}
.hwb-models td{padding:2px 6px;height:22px;border-bottom:1px solid color-mix(in srgb,var(--ui-stroke-secondary) 55%,transparent);vertical-align:middle;white-space:nowrap}
.hwb-models tr:hover td{background:var(--chrome-action-hover)}
.hwb-model-name{color:var(--ui-text-secondary);max-width:190px;overflow:hidden;text-overflow:ellipsis}
.hwb-badge{margin-left:5px;padding:0 4px;border-radius:3px;font-size:9px;line-height:14px;color:var(--ui-success,#009273);background:color-mix(in srgb,var(--ui-success,#009273) 14%,transparent);white-space:nowrap}
.hwb-test{padding:0 5px;height:16px;font-size:9px;line-height:16px;border-radius:3px;border:1px solid var(--ui-stroke-secondary);background:transparent;color:var(--ui-text-tertiary);cursor:pointer}
.hwb-test:hover{color:var(--ui-text-primary);border-color:var(--ui-text-tertiary)}
.hwb-test-pending{font-size:9px;color:var(--ui-text-tertiary)}
.hwb-test-result{font-size:9px;color:var(--ui-danger,#c0392b);white-space:nowrap}
.hwb-test-result[data-ok="true"]{color:var(--ui-success,#009273)}
.hwb-num{font-variant-numeric:tabular-nums;text-align:right}
.hwb-eye{width:20px;height:20px;display:inline-flex;align-items:center;justify-content:center;border-radius:4px;border:0;background:none;cursor:pointer;color:var(--ui-text-tertiary)}
.hwb-eye[data-on=true]{color:var(--ui-accent)}
.hwb-eye:hover{background:var(--chrome-action-hover)}
.hwb-creditline{display:flex;align-items:baseline;gap:6px;padding:2px 0 4px}
.hwb-creditline-value{font-size:20px;line-height:24px;font-weight:600;font-variant-numeric:tabular-nums}
.hwb-search{height:28px;display:flex;align-items:center;padding:0 8px;border-bottom:1px solid var(--ui-stroke-secondary)}
.hwb-search input{width:100%;background:none;border:0;outline:0;font-size:12px;color:var(--ui-text-primary)}
.hwb-pool-bar{display:flex;flex-wrap:wrap;align-items:center;gap:4px;padding:2px 4px 4px}
.hwb-select{height:20px;max-width:100%;font-size:11px;color:var(--ui-text-primary);background:var(--ui-fill-secondary);border:1px solid var(--ui-stroke-secondary);border-radius:4px;padding:0 3px;outline:0}
.hwb-select:disabled{color:var(--ui-text-quaternary);cursor:not-allowed}
.hwb-select[data-warn=true]{border-color:var(--ui-danger,#c0392b)}
.hwb-prow{display:flex;align-items:center;gap:5px;min-height:26px;padding:2px 4px;border-radius:4px;min-width:0;font-size:12px}
.hwb-prow:hover{background:var(--chrome-action-hover)}
.hwb-prow[data-active=true]{box-shadow:inset 2px 0 0 var(--ui-accent)}
.hwb-prow-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-prow-sub{display:block;font-size:10px;line-height:13px;color:var(--ui-text-quaternary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hwb-check{flex-shrink:0;width:12px;height:12px;margin:0;accent-color:var(--ui-accent);cursor:pointer}
.hwb-tag{flex-shrink:0;padding:0 4px;border-radius:3px;font-size:9px;line-height:14px;white-space:nowrap;color:var(--ui-text-tertiary);background:var(--ui-fill-secondary)}
.hwb-tag[data-tone=warn]{color:var(--ui-warning,#c98a1b);background:color-mix(in srgb,var(--ui-warning,#c98a1b) 16%,transparent)}
.hwb-tag[data-tone=bad]{color:var(--ui-danger,#c0392b);background:color-mix(in srgb,var(--ui-danger,#c0392b) 14%,transparent)}
.hwb-tag[data-tone=good]{color:var(--ui-success,#009273);background:color-mix(in srgb,var(--ui-success,#009273) 14%,transparent)}
.hwb-mini{flex-shrink:0;padding:0 5px;height:17px;font-size:9px;line-height:15px;border-radius:3px;border:1px solid var(--ui-stroke-secondary);background:transparent;color:var(--ui-text-tertiary);cursor:pointer;white-space:nowrap}
.hwb-mini:hover:not(:disabled){color:var(--ui-text-primary);border-color:var(--ui-text-tertiary)}
.hwb-mini:disabled{opacity:.45;cursor:not-allowed}
.hwb-mini[data-tone=accent]{color:var(--ui-accent);border-color:color-mix(in srgb,var(--ui-accent) 45%,transparent)}
.hwb-mini[data-confirm=true]{color:var(--ui-danger,#c0392b);border-color:color-mix(in srgb,var(--ui-danger,#c0392b) 55%,transparent)}
.hwb-note{font-size:10px;line-height:14px;color:var(--ui-text-quaternary);padding:1px 4px 3px}
.hwb-note[data-tone=bad]{color:var(--ui-danger,#c0392b)}
.hwb-confirm{margin:4px;padding:6px 8px;border-radius:6px;border:1px solid color-mix(in srgb,var(--ui-danger,#c0392b) 45%,transparent);background:color-mix(in srgb,var(--ui-danger,#c0392b) 8%,transparent);display:flex;flex-direction:column;gap:5px}
.hwb-confirm-title{font-size:11px;font-weight:600;color:var(--ui-danger,#c0392b)}
.hwb-benefit{display:flex;align-items:center;gap:5px;min-height:22px;padding:1px 4px;font-size:11px;min-width:0}
.hwb-benefit-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-secondary)}
.hwb-mset{border-top:1px solid color-mix(in srgb,var(--ui-stroke-secondary) 55%,transparent);padding:4px}
.hwb-mset:first-child{border-top:0}
.hwb-mset-head{display:flex;align-items:center;gap:5px;min-width:0}
.hwb-mset-id{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;color:var(--ui-text-primary)}
.hwb-mset-fields{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;padding:2px 0 0}
.hwb-field{display:flex;align-items:center;gap:4px;font-size:10px;color:var(--ui-text-tertiary);min-width:0}
.hwb-num-input{width:74px;height:18px;font-size:10px;font-variant-numeric:tabular-nums;color:var(--ui-text-primary);background:var(--ui-fill-secondary);border:1px solid var(--ui-stroke-secondary);border-radius:3px;padding:0 3px;outline:0}
.hwb-num-input[data-warn=true]{border-color:var(--ui-danger,#c0392b)}
.hwb-busy{display:inline-flex;align-items:center;gap:3px;font-size:9px;line-height:14px;color:var(--ui-text-tertiary);white-space:nowrap}
.hwb-busy-dot{width:6px;height:6px;border-radius:50%;background:var(--ui-text-quaternary);flex-shrink:0}
.hwb-busy[data-level=idle] .hwb-busy-dot{background:var(--ui-success,#009273)}
.hwb-busy[data-level=normal] .hwb-busy-dot{background:var(--ui-warning,#c98a1b)}
.hwb-busy[data-level=busy] .hwb-busy-dot{background:var(--ui-danger,#c0392b)}
.hwb-price{font-size:9px;color:var(--ui-text-quaternary);white-space:nowrap}
.hwb-price[data-promo=true]{color:var(--ui-warning,#c98a1b)}
.hwb-ie{display:flex;flex-direction:column;gap:4px;padding:2px 4px}
.hwb-ie-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px}
.hwb-ie-list{max-height:132px;overflow-y:auto;font-size:10px;line-height:15px;color:var(--ui-text-secondary)}
`

// ── helpers ───────────────────────────────────────────────────────────────────

function fmtCredits(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  return number.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function fmtUptime(seconds) {
  const total = Number(seconds)
  if (!Number.isFinite(total) || total <= 0) return '—'
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (days) return `${days}d ${hours}h`
  if (hours) return `${hours}h ${minutes}m`
  return `${minutes}m`
}

function backendLabel(backend) {
  return backend === 'global' ? 'WorkBuddy AI' : backend === 'domestic' ? 'WorkBuddy' : backend || '—'
}

// The SHIM serves models; `bridge` probes the retired 8790 proxy, which is an optional
// observation surface. Every runtime-state read goes through here so the panel cannot report
// "未运行" for a working install again.
function runtimeOf(status) {
  const shim = status && status.shim
  if (shim && typeof shim === 'object') {
    return { running: Boolean(shim.running), ok: shim.ok !== false, port: shim.port, source: 'shim' }
  }
  const bridge = (status && status.bridge) || {}
  return { running: Boolean(bridge.running), ok: bridge.authenticated !== false,
           port: bridge.port, source: 'bridge' }
}

function toneFor(status) {
  if (!status) return 'muted'
  const runtime = runtimeOf(status)
  if (!runtime.running) return 'bad'
  return runtime.ok ? 'good' : 'warn'
}

// ── polling interval ──────────────────────────────────────────────────────────
//
// One value drives every poll in this plugin. It lives in localStorage rather
// than ctx.storage so the CLI-written dashboard and a second desktop window
// agree on it; a broken/absent localStorage degrades to the 5-minute default.

const POLL_KEY = 'hwb.poll.minutes'
const POLL_CHOICES = [1, 5, 10, 30, 60]
const POLL_DEFAULT = 5
const pollListeners = new Set()

function readPollMinutes() {
  try {
    const stored = Number(window.localStorage.getItem(POLL_KEY))
    if (POLL_CHOICES.includes(stored)) return stored
  } catch {
    /* no storage (private mode) — the default is still correct */
  }
  return POLL_DEFAULT
}

function writePollMinutes(minutes) {
  const value = POLL_CHOICES.includes(Number(minutes)) ? Number(minutes) : POLL_DEFAULT
  try {
    window.localStorage.setItem(POLL_KEY, String(value))
  } catch {
    /* the in-memory listeners below still update this window */
  }
  for (const listener of pollListeners) listener(value)
}

function usePollMinutes() {
  const [minutes, setMinutes] = useState(readPollMinutes)
  useEffect(() => {
    const listener = value => setMinutes(value)
    pollListeners.add(listener)
    const onStorage = event => {
      if (!event.key || event.key === POLL_KEY) setMinutes(readPollMinutes())
    }
    window.addEventListener('storage', onStorage)
    return () => {
      pollListeners.delete(listener)
      window.removeEventListener('storage', onStorage)
    }
  }, [])
  return [minutes, writePollMinutes]
}

function useStatus(ctx, pollMs) {
  return useQuery({
    queryKey: [ID, 'status'],
    queryFn: () => ctx.rest('/status'),
    refetchInterval: pollMs,
    staleTime: Math.min(30_000, pollMs),
    retry: 1
  })
}

function useCredits(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'credits'],
    queryFn: () => ctx.rest('/credits'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(60_000, pollMs),
    retry: 1
  })
}

/** The balance WorkBuddy itself shows: the active account's live credits. */
/** HH:MM for a poll timestamp; a never-fetched query reads as a dash, not 00:00. */
function stampOf(at) {
  if (!at) return '—'
  const when = new Date(at)
  return `${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}`
}

function activeBalance(credits) {
  const rows = credits?.accounts || []
  const active = rows.find(row => row.active)
  if (active && active.ok) return active.live_remaining
  const first = rows.find(row => row.ok)
  return first ? first.live_remaining : null
}

function useModels(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'models'],
    queryFn: () => ctx.rest('/models'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(300_000, pollMs),
    retry: 1
  })
}

/** The app-channel roster: multipliers, promo badges, subscription tiers. */
function useRoster(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'roster'],
    queryFn: () => ctx.rest('/roster'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(600_000, pollMs),
    retry: 1
  })
}

/** The account pool: members, order, hidden set, per-account capabilities. */
function usePool(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'pool'],
    queryFn: () => ctx.rest('/pool'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(30_000, pollMs),
    retry: 1
  })
}

/**
 * Credential health: refused upstream vs no login at all. The two need different
 * advice, so the card asks rather than inferring from the bridge's `authenticated`.
 */
function useAccountHealth(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'account-health'],
    queryFn: () => ctx.rest('/accounts/health'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(30_000, pollMs),
    retry: 1
  })
}

/** Claimable campaigns per account. Read-only; claiming is a separate call. */
function useBenefits(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'benefits'],
    queryFn: () => ctx.rest('/benefits'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(120_000, pollMs),
    retry: 1
  })
}

/** Per-model settings: what the user wants, folded with what the roster says. */
function useModelSettings(ctx, enabled, pollMs) {
  return useQuery({
    queryKey: [ID, 'model-settings'],
    queryFn: () => ctx.rest('/models/settings'),
    enabled,
    refetchInterval: pollMs,
    staleTime: Math.min(60_000, pollMs),
    retry: 1
  })
}

/**
 * Load per model, for the ids currently on screen. A failure is silent by
 * design: this is decoration, and a 404 (the global gateway has no such route)
 * must never push an error row into a table that is otherwise fine.
 */
function useBusy(ctx, ids, pollMs) {
  const key = (ids || []).slice(0, 50).join(',')
  return useQuery({
    queryKey: [ID, 'busy', key],
    queryFn: () => ctx.rest(`/busy?ids=${encodeURIComponent(key)}`),
    enabled: key.length > 0,
    refetchInterval: pollMs,
    staleTime: Math.min(60_000, pollMs),
    retry: 0
  })
}

/** model id → the badges the app draws after the model name. */
function rosterIndex(roster) {
  const index = new Map()
  for (const model of roster?.models || []) {
    const badges = (model.promotions || []).map(promo => promo.label)
    if (model.tier?.label) badges.push(model.tier.label)
    if (badges.length) index.set(model.id, badges)
  }
  return index
}

/** model id → the promo labels only (a tier badge is not a price promotion). */
function promoIndex(roster) {
  const index = new Map()
  for (const model of roster?.models || []) {
    const labels = (model.promotions || []).map(promo => promo.label).filter(Boolean)
    if (labels.length) index.set(model.id, labels)
  }
  return index
}

/** The multiplier as a number: the catalog spells it ``x0.69 credits``. */
function multiplierOf(model) {
  const raw = model?.credits
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw
  const match = String(raw || '').match(/-?\d+(?:\.\d+)?/)
  if (!match) return null
  const value = Number(match[0])
  return Number.isFinite(value) ? value : null
}

/** ``0.69`` keeps its own precision; ``1`` reads as ``1.0`` like the app shows it. */
function fmtMultiplier(value) {
  if (!Number.isFinite(value)) return '—'
  return Number.isInteger(value) ? value.toFixed(1) : String(value)
}

/**
 * Promo price: multiplier × 0.06, rendered the way the app's own tag reads it
 * (``1.0 → 0.06``). Only models with an active promotion get one — a price
 * that is not discounted must not look discounted.
 */
const PROMO_PRICE_FACTOR = 0.06

function discountLabel(model, promoted) {
  if (!promoted) return null
  const multiplier = multiplierOf(model)
  if (multiplier == null) return null
  return `${fmtMultiplier(multiplier)} → ${(multiplier * PROMO_PRICE_FACTOR).toFixed(2)}`
}

// ── load (busy) ───────────────────────────────────────────────────────────────

const BUSY_FIELDS = [
  'busy', 'busyLevel', 'busy_level', 'load', 'loadLevel', 'queue', 'queued', 'queueing',
  'running', 'usage', 'utilization', 'occupancy', 'concurrency', 'level', 'state', 'status'
]

/** The upstream's own levels (`src/busy.ts`), plus our own word for "no answer". */
const BUSY_LEVELS = ['idle', 'normal', 'busy', 'congested', 'unavailable']

function busyLevelOf(value) {
  if (value == null) return 'unknown'
  if (typeof value === 'boolean') return value ? 'busy' : 'idle'
  const text = String(value).trim().toLowerCase()
  if (!text) return 'unknown'
  // The app's own enum, and nothing else. Upstream never publishes a load level
  // as a number, and a level derived from a number or from a field that merely
  // *looks* like load is a fact upstream did not state — upstream's own rule is
  // "a made-up load badge is worse than no badge", so anything unrecognised is
  // `unknown` and draws nothing.
  if (BUSY_LEVELS.includes(text)) return text
  return 'unknown'
}

function busyRowList(data) {
  if (Array.isArray(data)) return data.filter(row => row && typeof row === 'object')
  if (!data || typeof data !== 'object') return []
  for (const key of ['models', 'list', 'items', 'rows', 'data']) {
    if (Array.isArray(data[key])) return data[key].filter(row => row && typeof row === 'object')
  }
  // ``{"glm-5.2": 0.3}`` — a map keyed by id is a legitimate answer too.
  return Object.entries(data)
    .filter(([, value]) => value != null)
    .map(([id, value]) => (value && typeof value === 'object' ? { id, ...value } : { id, busy: value }))
}

/** model id → 'idle' | 'normal' | 'busy' | 'unknown'. */
function busyIndex(payload) {
  const data = payload && payload.data !== undefined ? payload.data : payload
  const rows = busyRowList(data)
  const picked = new Map()
  for (const row of rows) {
    const id = String(row.modelId || row.model_id || row.model || row.id || '').trim()
    if (!id) continue
    let value = null
    for (const field of BUSY_FIELDS) {
      if (row[field] !== undefined && row[field] !== null) {
        value = row[field]
        break
      }
    }
    if (value && typeof value === 'object') {
      value = value.level ?? value.busy ?? value.value ?? value.state ?? null
    }
    picked.set(id, value)
  }
  // No percentage rescaling and no numeric thresholds: `busy_level` is a word,
  // and guessing a level from a bare number is exactly what upstream forbids.
  const index = new Map()
  for (const [id, value] of picked) {
    index.set(id, busyLevelOf(value))
  }
  return index
}

function busyText(level, t) {
  if (level === 'idle') return t('busyIdle')
  if (level === 'normal') return t('busyNormal')
  if (level === 'busy') return t('busyBusy')
  return '—'
}

// ── pool / benefits helpers ───────────────────────────────────────────────────

const POOL_ORDERS = ['available', 'expiring', 'credits', 'newest']

function orderLabel(order, t) {
  if (order === 'expiring') return t('orderExpiring')
  if (order === 'credits') return t('orderCredits')
  if (order === 'newest') return t('orderNewest')
  return t('orderAvailable')
}

/** Enterprise/education seat, from the bridge row or a pool row. */
function isEnterpriseAccount(row) {
  if (!row || typeof row !== 'object') return false
  for (const block of [row.account, row]) {
    if (!block || typeof block !== 'object') continue
    for (const key of ['enterpriseId', 'enterprise_id', 'enterprise']) {
      const value = block[key]
      if (value === true) return true
      if (typeof value === 'string' && value.trim()) return true
      if (typeof value === 'number' && value) return true
    }
  }
  return false
}

function accountName(row, fallback) {
  return String(row?.nickname || row?.name || row?.uid || row?.id || fallback || '')
}

function expiryText(value) {
  if (value == null || value === '') return ''
  const text = String(value).trim()
  if (/^\d+(?:\.\d+)?$/.test(text)) {
    const days = Number(text)
    return days <= 0 ? '今天到期' : `${days} 天后到期`
  }
  // The ledger publishes ``YYYY-MM-DD HH:MM:SS``, not a day count.
  const moment = text.replace('T', ' ').slice(0, 16)
  return moment ? `${moment} 到期` : ''
}

function useActions(ctx, t) {
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: [ID] })
  const notify = (message, kind = 'info') => host.notify({ kind, message })
  const checkin = useMutation({
    mutationFn: () => ctx.rest('/checkin', { method: 'POST' }),
    onSuccess: result => {
      invalidate()
      haptic('selection')
      if (result?.ok) {
        notify(`已签到 +${fmtCredits(result.today_credit)} 积分（连续 ${result.streak_days ?? '?'} 天）`, 'success')
        return
      }
      const reason = String(result?.error || '未知错误')
      // The bridge answers 400 "今天已签到" — that is the expected state, not a failure.
      if (reason.includes('已签到')) notify('今天已经签到过了', 'info')
      else notify(`签到失败：${reason}`, 'error')
    },
    onError: error => notify(`签到失败：${error.message}`, 'error')
  })
  const activate = useMutation({
    mutationFn: id => ctx.rest('/accounts/activate', { method: 'POST', body: { id } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const settings = useMutation({
    mutationFn: changes => ctx.rest('/settings', { method: 'POST', body: changes }),
    onSuccess: invalidate
  })
  const vision = useMutation({
    mutationFn: body => ctx.rest('/models/vision', { method: 'POST', body }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const probe = useMutation({
    mutationFn: ({ model, input_tokens }) => ctx.rest('/probe', { method: 'POST', body: { model, input_tokens } })
  })
  const remove = useMutation({
    mutationFn: id => ctx.rest('/accounts/delete', { method: 'POST', body: { id } }),
    onSuccess: result => {
      invalidate()
      if (result?.ok) {
        haptic('selection')
        notify(t('removed'), 'success')
        return
      }
      notify(`${t('removeFailed')}：${result?.error || 'unknown'}`, 'error')
    },
    onError: error => notify(`${t('removeFailed')}：${error.message}`, 'error')
  })
  const finishLogin = () => {
    invalidate()
    haptic('selection')
    notify(t('added'), 'success')
  }
  // ── account pool ──
  const poolMembers = useMutation({
    mutationFn: ids => ctx.rest('/pool/members', { method: 'POST', body: { ids } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const poolOrder = useMutation({
    mutationFn: order => ctx.rest('/pool/order', { method: 'POST', body: { order } }),
    onSuccess: invalidate
  })
  const poolEnabled = useMutation({
    mutationFn: enabled => ctx.rest('/pool/enabled', { method: 'POST', body: { enabled } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const poolCheckin = useMutation({
    mutationFn: ids => ctx.rest('/pool/checkin', { method: 'POST', body: { ids } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const poolProbe = useMutation({
    mutationFn: ({ ids, model }) => ctx.rest('/pool/probe', { method: 'POST', body: { ids, model } }),
    onSuccess: invalidate
  })
  const hideAccount = useMutation({
    mutationFn: accountId => ctx.rest('/accounts/hide', { method: 'POST', body: { account_id: accountId } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const unhideAccount = useMutation({
    mutationFn: accountId => ctx.rest('/accounts/unhide', { method: 'POST', body: { account_id: accountId } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  // ── per-model settings ──
  const saveModelSettings = useMutation({
    mutationFn: models => ctx.rest('/models/settings', { method: 'POST', body: { models } }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  const resetModelSettings = useMutation({
    mutationFn: () => ctx.rest('/models/settings/reset', { method: 'POST' }),
    onSuccess: () => {
      invalidate()
      haptic('selection')
    }
  })
  // ── benefits ──
  const claimBenefit = useMutation({
    mutationFn: kind => ctx.rest('/benefits/claim', { method: 'POST', body: { kind } }),
    onSuccess: result => {
      invalidate()
      if (result?.ok) {
        haptic('selection')
        notify(`领取成功${result?.message ? `：${result.message}` : ''}`, 'success')
        return
      }
      notify(`领取失败：${result?.message || result?.error || `HTTP ${result?.status ?? '?'}`}`, 'error')
    },
    onError: error => notify(`领取失败：${error.message}`, 'error')
  })
  const bridgeAction = useMutation({
    mutationFn: action => ctx.rest('/service', { method: 'POST', body: { action } }),
    onSuccess: (result, action) => {
      invalidate()
      notify(`服务${action === 'restart' ? '重启' : action === 'start' ? '启动' : '停止'}：${result?.result?.detail || '完成'}`, result?.ok ? 'success' : 'error')
    },
    onError: error => notify(`服务操作失败：${error.message}`, 'error')
  })
  return {
    checkin,
    activate,
    settings,
    vision,
    bridgeAction,
    remove,
    finishLogin,
    notify,
    probe,
    poolMembers,
    poolOrder,
    poolEnabled,
    poolCheckin,
    poolProbe,
    hideAccount,
    unhideAccount,
    saveModelSettings,
    resetModelSettings,
    claimBenefit
  }
}

// ── shared pieces ─────────────────────────────────────────────────────────────

function CreditsLine({ status, credits, t }) {
  const checkin = status?.checkin || {}
  const live = activeBalance(credits)
  const totalLive = credits?.ok ? credits.total_remaining : null
  const primary = live != null ? live : checkin.ok === false ? null : checkin.total_credits
  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-creditline',
        children: [
          jsx('span', { className: 'hwb-creditline-value', children: fmtCredits(primary) }),
          jsx('span', { className: 'hwb-muted', children: live != null ? t('balanceUnit') : t('creditsUnit') }),
          jsx('span', { className: 'hwb-foot-spacer' }),
          jsx('span', {
            className: 'hwb-muted',
            children: `${t('streak')} ${checkin.streak_days ?? 0} ${t('days')}`
          })
        ]
      }),
      jsx('div', {
        className: 'hwb-muted',
        children: totalLive == null
          ? `${t('checkinPoints')} ${fmtCredits(checkin.total_credits)}`
          : `${t('allAccounts')} ${fmtCredits(totalLive)} · ${t('checkinPoints')} ${fmtCredits(checkin.total_credits)}`
      }),
      jsx('div', {
        className: 'hwb-muted',
        children: checkin.ok === false
          ? t('error')
          : `${checkin.today_checked_in ? t('checkedIn') : t('notCheckedIn')} · +${fmtCredits(checkin.today_credit)} / ${fmtCredits(checkin.daily_credit)}`
      })
    ]
  })
}

/**
 * One line above the account list, and only when it says something the user can
 * act on. A refused credential keeps the list on screen: those accounts are still
 * real, they just need a fresh login — the other accounts keep working meanwhile.
 */
function AccountHealthLine({ health }) {
  if (!health || health.ok === false) return null
  const rejected = health.rejected || []
  if (!rejected.length && !health.signed_out) return null
  return jsx('div', {
    className: 'hwb-note',
    'data-tone': rejected.length ? 'bad' : 'muted',
    children: health.recovery || (rejected.length ? '凭据被上游拒绝，重新登录这些账号即可' : '去登录一次')
  })
}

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


function AccountRows({ status, credits, actions, t, ctx, health }) {
  const accounts = status?.accounts || []
  const byId = new Map((credits?.accounts || []).map(row => [row.id, row]))
  // The exclusion code and the recovery instant live in the pool block, not on the
  // account row: `status.accounts` is the credential list, `web.poolAccounts` is what
  // the pool decided about each one.
  const poolById = new Map(
    ((status?.web?.poolAccounts) || []).map(row => [String(row.id), row]))
  const rejected = new Set((health?.rejected || []).map(String))
  const [confirmId, setConfirmId] = useState(null)
  return jsxs('div', {
    children: [
      accounts.length
        ? null
        : jsx('div', {
            className: 'hwb-muted',
            style: { padding: '0 8px' },
            children: health?.signed_out ? '还没有账号：点下面「添加账号」登录一次' : t('noAccounts')
          }),
      jsx('table', { className: 'hwb-table', children: jsxs('thead', { children: jsx('tr', { children: [
        jsx('th', { children: t('accounts') }),
        jsx('th', { className: 'hwb-num', children: t('creditsUnit') }),
      ] }) }) }),
      jsx('table', { className: 'hwb-table', children: jsx('tbody', { children: accounts.map(account => {
        const row = byId.get(account.id)
        const balance = row && row.ok ? fmtCredits(row.live_remaining)
          : row && row.live_remaining != null ? fmtCredits(row.live_remaining) : '—'
        const pooled = poolById.get(String(account.id)) || {}
        const code = pooled.excludedBy
        const phrase = fmtRecovery(pooled.retryAtMs, t)
        const label = (t('exclusions') && t('exclusions')[code]) || ''
        const mark = [label, phrase].filter(Boolean).join(' · ')
        const isCurrent = account.active === true
        return jsxs('tr', {
          'data-current': isCurrent,
          children: [
            jsx('th', { children: jsx('button', {
              type: 'button',
              className: 'hwb-switch',
              title: isCurrent ? t('active') : `${t('switchTo')} ${account.nickname || account.uid}`,
              onClick: () => {
                if (!isCurrent && !actions.activate.isPending) actions.activate.mutate(account.id)
              },
              children: [
                jsx(StatusDot, { tone: isCurrent ? 'good' : 'muted' }),
                jsxs('span', { className: 'hwb-who', children: [
                  jsx('span', {
                    className: 'hwb-who-name',
                    children: account.nickname || account.uid,
                  }),
                  // SECOND LINE under the name. DSH puts 「当前选用」 here in green and the
                  // refusal reason in amber; one line for both made this list unreadable.
                  mark
                    ? jsx('span', {
                        className: 'hwb-who-mark',
                        'data-tone': code ? 'warn' : 'current',
                        children: mark,
                      })
                    : (isCurrent
                        ? jsx('span', {
                            className: 'hwb-who-mark',
                            'data-tone': 'current',
                            children: t('currentMark'),
                          })
                        : null),
                ] }),
              ],
            }) }),
            jsx('td', { className: 'hwb-num', children: balance }),
          ],
        })
      }) }) }),
      jsx(AddAccount, { ctx, actions, t })
    ]
  })
}

function AddAccount({ ctx, actions, t }) {
  const [open, setOpen] = useState(false)
  const [backend, setBackend] = useState('domestic')
  const [job, setJob] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!job?.id) return undefined
    let alive = true
    const tick = async () => {
      try {
        const next = await ctx.rest(`/accounts/login/${job.id}`)
        if (!alive) return
        setJob(previous => ({ ...(previous || {}), ...(next || {}) }))
        const state = String(next?.status || '')
        if (state === 'succeeded' || next?.account_id) {
          setJob(null)
          setOpen(false)
          setBusy(false)
          actions.finishLogin()
        } else if (state === 'failed' || state === 'cancelled') {
          setError(next?.error || state)
          setBusy(false)
        }
      } catch (failure) {
        if (alive) {
          setError(failure.message)
          setBusy(false)
        }
      }
    }
    void tick()
    const timer = setInterval(tick, 2000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [job?.id])

  const start = async () => {
    setBusy(true)
    setError(null)
    setJob(null)
    try {
      const result = await ctx.rest('/accounts/login', { method: 'POST', body: { backend } })
      if (!result?.id) throw new Error(result?.error || 'login failed')
      setJob(result)
    } catch (failure) {
      setError(failure.message)
      setBusy(false)
    }
  }

  if (!open) {
    return jsx('div', {
      className: 'hwb-add',
      children: jsx(Button, {
        size: 'micro',
        variant: 'ghost',
        onClick: () => {
          setOpen(true)
          setError(null)
        },
        children: `+ ${t('addAccount')}`
      })
    })
  }

  return jsxs('div', {
    className: 'hwb-login',
    children: [
      jsxs('div', {
        className: 'hwb-add',
        style: { padding: 0 },
        children: [
          jsx(Button, { size: 'micro', variant: backend === 'domestic' ? 'secondary' : 'ghost', disabled: busy, onClick: () => setBackend('domestic'), children: t('domestic') }),
          jsx(Button, { size: 'micro', variant: backend === 'global' ? 'secondary' : 'ghost', disabled: busy, onClick: () => setBackend('global'), children: t('globalLabel') }),
          jsx('span', { className: 'hwb-foot-spacer' }),
          jsx(Button, { size: 'micro', variant: 'primary', disabled: busy, onClick: start, children: busy ? t('loginWaiting') : t('loginStart') })
        ]
      }),
      job?.auth_url
        ? jsxs('div', {
            children: [
              jsx('div', { className: 'hwb-login-url', children: job.auth_url }),
              jsxs('div', {
                className: 'hwb-add',
                style: { padding: 0 },
                children: [
                  jsx(Button, { size: 'micro', variant: 'secondary', onClick: () => void ctx.os.openExternal(job.auth_url), children: t('openLink') }),
                  jsx(Button, { size: 'micro', variant: 'ghost', onClick: () => void ctx.os.writeClipboard(job.auth_url), children: t('copyLink') })
                ]
              })
            ]
          })
        : null,
      error ? jsx('div', { className: 'hwb-err', style: { padding: 0 }, children: error }) : null,
      jsx('div', { className: 'hwb-muted', children: t('loginHint') }),
      jsx(Button, {
        size: 'micro',
        variant: 'ghost',
        onClick: () => {
          setOpen(false)
          setJob(null)
          setError(null)
          setBusy(false)
        },
        children: t('cancel')
      })
    ]
  })
}

function SettingRows({ status, actions, t }) {
  const settings = status?.settings || {}
  const pending = actions.settings.isPending
  const [pollMinutes, setPollMinutes] = usePollMinutes()
  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-toggle',
        children: [
          jsx('span', { children: t('pollInterval') }),
          jsx('select', {
            className: 'hwb-select',
            value: String(pollMinutes),
            'aria-label': t('pollInterval'),
            onChange: event => setPollMinutes(Number(event.target.value)),
            children: POLL_CHOICES.map(minutes =>
              jsx('option', { value: String(minutes), children: `${minutes} ${t('minutes')}` }, minutes)
            )
          })
        ]
      }),
      jsxs('label', {
        className: 'hwb-toggle',
        children: [
          jsx('span', { children: t('autoSwitch') }),
          jsx(Switch, {
            checked: Boolean(settings.auto_switch_on_429),
            disabled: pending,
            onCheckedChange: value => actions.settings.mutate({ auto_switch_on_429: value })
          })
        ]
      }),
      jsxs('div', {
        className: 'hwb-toggle',
        children: [
          jsx('span', { children: t('cooldown') }),
          jsx('div', {
            className: 'hwb-add',
            style: { padding: 0 },
            children: [30, 60, 120, 300].map(seconds =>
              jsx(Button, {
                size: 'micro',
                variant: Number(settings.default_cooldown_seconds) === seconds ? 'secondary' : 'ghost',
                disabled: pending,
                onClick: () => actions.settings.mutate({ default_cooldown_seconds: seconds }),
                children: `${seconds}${t('cooldownUnit')}`
              }, seconds)
            )
          })
        ]
      }),
      jsxs('label', {
        className: 'hwb-toggle',
        children: [
          jsx('span', { children: t('autoCheckin') }),
          jsx(Switch, {
            checked: Boolean(settings.auto_checkin_enabled),
            disabled: pending,
            onCheckedChange: value => actions.settings.mutate({ auto_checkin_enabled: value })
          })
        ]
      })
    ]
  })
}

function ModelTable({ models, actions, t, limit, roster, busy }) {
  const rows = (models || []).slice(0, limit || 200)
  const badges = rosterIndex(roster)
  const promoted = promoIndex(roster)
  const [results, setResults] = useState({})
  if (!rows.length) return jsx('div', { className: 'hwb-muted', children: t('noModels') })
  return jsxs('table', {
    className: 'hwb-models',
    children: [
      jsx('thead', {
        children: jsxs('tr', {
          children: [
            jsx('th', { children: 'id' }),
            jsx('th', { children: 'ctx' }),
            jsx('th', { className: 'hwb-num', children: t('models') === '模型' ? '倍率' : '×' }),
            jsx('th', { children: t('busyTitle') }),
            jsx('th', { children: '' }),
            jsx('th', { children: '' })
          ]
        })
      }),
      jsx('tbody', {
        children: rows.map(model => {
          const level = busy?.get(model.id) || 'unknown'
          const discount = discountLabel(model, promoted.has(model.id))
          return jsxs('tr', {
            children: [
              jsxs('td', {
                children: [
                  jsx('div', { children: model.id }),
                  jsxs('div', {
                    className: 'hwb-model-name',
                    children: [
                      model.name || '',
                      (badges.get(model.id) || []).map(label =>
                        jsx('span', { className: 'hwb-badge', children: label }, label)
                      )
                    ]
                  })
                ]
              }),
              jsx('td', { className: 'hwb-num', children: model.maxInputTokens ? `${Math.round(model.maxInputTokens / 1000)}k` : '—' }),
              jsxs('td', {
                className: 'hwb-num',
                children: [
                  jsx('span', { children: String(model.credits || '—').replace(' credits', '') }),
                  discount
                    ? jsx('div', { className: 'hwb-price', 'data-promo': true, title: t('discount'), children: discount })
                    : null
                ]
              }),
              jsx('td', {
                children: jsxs('span', {
                  className: 'hwb-busy',
                  'data-level': level,
                  title: `${t('busyTitle')}：${busyText(level, t)}`,
                  children: [
                    jsx('span', { className: 'hwb-busy-dot' }),
                    jsx('span', { children: busyText(level, t) })
                  ]
                })
              }),
              jsx('td', {
                children: jsx(Tip, {
                  label: model.vision ? t('visionOn') : t('visionOff'),
                  children: jsx('button', {
                    type: 'button',
                    className: 'hwb-eye',
                    'data-on': model.vision === true,
                    'aria-label': model.vision ? t('visionOn') : t('visionOff'),
                    disabled: actions.vision.isPending,
                    onClick: () => actions.vision.mutate({ model: model.id, vision: !model.vision }),
                    children: jsx(model.vision ? icons.Eye : icons.EyeOff, { size: 12 })
                  })
                })
              }),
              jsx('td', {
                children: (() => {
                  const result = results[model.id]
                  if (!result) {
                    return jsx('button', {
                      type: 'button',
                      className: 'hwb-test',
                      disabled: actions.probe.isPending,
                      onClick: async () => {
                        setResults(previous => ({ ...previous, [model.id]: { pending: true } }))
                        try {
                          const answer = await actions.probe.mutateAsync({ model: model.id })
                          setResults(previous => ({ ...previous, [model.id]: answer }))
                        } catch (error) {
                          setResults(previous => ({ ...previous, [model.id]: { ok: false, outcome: 'failed', reason: String(error) } }))
                        }
                      },
                      children: t('test')
                    })
                  }
                  if (result.pending) {
                    return jsx('span', { className: 'hwb-test-pending', children: t('testing') })
                  }
                  const label = result.ok
                    ? `✓ ${t('testOk')}`
                    : `✗ ${result.outcome}${result.retry_at ? ` · ${result.retry_at.slice(0, 16).replace('T', ' ')} ${t('testRetry')}` : ` · ${t('testNoEta')}`}`
                  return jsx('span', {
                    className: 'hwb-test-result',
                    'data-ok': result.ok === true,
                    title: result.reason || '',
                    children: label
                  })
                })()
              })
            ]
          }, model.id)
        })
      })
    ]
  })
}

// ── account pool ──────────────────────────────────────────────────────────────

function ErrorLine({ t, label, error }) {
  if (!error) return null
  const message = error?.message || String(error)
  return jsx('div', { className: 'hwb-err', children: `${label}${t('loadFailed')}：${message}` })
}

function PoolSection({ ctx, t, pollMs }) {
  const pool = usePool(ctx, true, pollMs)
  const models = useModels(ctx, true, pollMs)
  const benefits = useBenefits(ctx, true, pollMs)
  const actions = useActions(ctx, t)
  const [draft, setDraft] = useState(null)
  const [checkinRows, setCheckinRows] = useState({})
  const [probeRows, setProbeRows] = useState({})
  const [probeOpen, setProbeOpen] = useState(false)
  const [probeModel, setProbeModel] = useState('')
  const [hideConfirm, setHideConfirm] = useState(null)

  const data = pool.data
  const state = data?.state || {}
  const rows = data?.accounts || []
  const memberIds = draft ?? (data?.members || [])
  const memberSet = new Set(memberIds)
  const modelIds = (models.data?.models || []).map(model => model.id)
  const targetIds = memberIds.length ? memberIds : rows.map(row => row.id)
  const effectiveProbeModel = probeModel || modelIds[0] || ''
  const busyCheckin = actions.poolCheckin.isPending

  const claimableKinds = accountId => {
    const account = (benefits.data?.accounts || []).find(item => item.id === accountId)
    return (account?.items || []).filter(item => item.state === 'claimable').map(item => item.kind)
  }

  const toggleMember = async (accountId, checked) => {
    const next = checked
      ? [...new Set([...memberIds, accountId])]
      : memberIds.filter(id => id !== accountId)
    setDraft(next)
    try {
      await actions.poolMembers.mutateAsync(next)
    } catch (error) {
      actions.notify(`保存成员失败：${error.message}`, 'error')
    } finally {
      setDraft(null)
    }
  }

  const runBatchCheckin = async () => {
    if (!targetIds.length) return
    try {
      const result = await actions.poolCheckin.mutateAsync(targetIds)
      const map = {}
      for (const row of result?.rows || []) map[row.account_id] = row
      setCheckinRows(map)
      const done = Object.values(map).filter(row => row.status === 'checked').length
      actions.notify(`批量签到完成：${done} 个账号今日签到成功`, done ? 'success' : 'info')
    } catch (error) {
      actions.notify(`批量签到失败：${error.message}`, 'error')
    }
  }

  const runBatchProbe = async () => {
    if (!targetIds.length || !effectiveProbeModel) return
    setProbeOpen(false)
    try {
      const result = await actions.poolProbe.mutateAsync({ ids: targetIds, model: effectiveProbeModel })
      const map = {}
      for (const row of result?.rows || []) map[row.account_id] = row
      setProbeRows(map)
      actions.notify(`批量测试完成：${effectiveProbeModel}`, 'info')
    } catch (error) {
      actions.notify(`批量测试失败：${error.message}`, 'error')
    }
  }

  const claimFor = async accountId => {
    const kinds = claimableKinds(accountId)
    if (!kinds.length) {
      actions.notify(t('noBenefits'), 'info')
      return
    }
    for (const kind of kinds) {
      try {
        await actions.claimBenefit.mutateAsync(kind)
      } catch {
        /* the mutation already reported it */
      }
    }
  }

  const hideRow = accountId => {
    if (hideConfirm !== accountId) {
      setHideConfirm(accountId)
      return
    }
    setHideConfirm(null)
    actions.hideAccount.mutate(accountId, {
      onError: error => actions.notify(`隐藏失败：${error.message}`, 'error')
    })
  }

  const statusOf = row => {
    if (!row) return null
    const text = row.status === 'checked' ? t('stChecked')
      : row.status === 'already' ? t('stAlready')
        : row.status === 'skipped' ? t('stSkipped')
          : t('stFailed')
    const tone = row.status === 'checked' ? 'good' : row.status === 'failed' ? 'bad' : 'warn'
    return { text, tone, detail: row.detail || '' }
  }

  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-head',
        children: [
          jsx('span', { className: 'hwb-head-title', children: t('pool') }),
          jsx('span', { className: 'hwb-muted', children: t('poolSwitch') }),
          jsx(Switch, {
            checked: Boolean(state.enabled),
            disabled: actions.poolEnabled.isPending || data == null,
            onCheckedChange: value =>
              actions.poolEnabled.mutate(value, {
                onError: error => actions.notify(`账号池开关失败：${error.message}`, 'error')
              })
          })
        ]
      }),
      pool.isLoading && data == null
        ? jsx('div', { className: 'hwb-err', children: jsx(GlyphSpinner, { ariaLabel: t('pool') }) })
        : null,
      jsx(ErrorLine, { t, label: t('pool'), error: pool.error }),
      data && data.ok === false
        ? jsx('div', { className: 'hwb-err', children: `${t('pool')}${t('loadFailed')}：${data.error || '未知错误'}` })
        : null,
      data
        ? jsxs('div', {
            className: 'hwb-pool-bar',
            children: [
              jsx('select', {
                className: 'hwb-select',
                value: POOL_ORDERS.includes(state.order) ? state.order : 'available',
                'aria-label': t('poolOrder'),
                onChange: event =>
                  actions.poolOrder.mutate(event.target.value, {
                    onError: error => actions.notify(`排序失败：${error.message}`, 'error')
                  }),
                children: POOL_ORDERS.map(order =>
                  jsx('option', { value: order, children: orderLabel(order, t) }, order)
                )
              }),
              jsx('button', {
                type: 'button',
                className: 'hwb-mini',
                disabled: busyCheckin || !targetIds.length,
                title: t('batchCheckin'),
                onClick: runBatchCheckin,
                children: busyCheckin ? t('checking') : t('batchCheckin')
              }),
              jsx('button', {
                type: 'button',
                className: 'hwb-mini',
                'data-tone': 'accent',
                disabled: actions.poolProbe.isPending || !targetIds.length || !effectiveProbeModel,
                title: t('batchProbe'),
                onClick: () => setProbeOpen(true),
                children: actions.poolProbe.isPending ? t('testing') : t('batchProbe')
              })
            ]
          })
        : null,
      probeOpen
        ? jsxs('div', {
            className: 'hwb-confirm',
            children: [
              jsx('div', { className: 'hwb-confirm-title', children: t('probeConfirmTitle') }),
              jsx('div', { className: 'hwb-note', 'data-tone': 'bad', children: t('probeWarn') }),
              jsxs('label', {
                className: 'hwb-field',
                children: [
                  jsx('span', { children: t('probeModel') }),
                  jsx('select', {
                    className: 'hwb-select',
                    value: effectiveProbeModel,
                    onChange: event => setProbeModel(event.target.value),
                    children: modelIds.length
                      ? modelIds.map(id => jsx('option', { value: id, children: id }, id))
                      : jsx('option', { value: '', children: t('noModels') })
                  })
                ]
              }),
              jsxs('div', {
                className: 'hwb-ie-row',
                children: [
                  jsx('button', {
                    type: 'button',
                    className: 'hwb-mini',
                    'data-tone': 'accent',
                    disabled: !effectiveProbeModel,
                    onClick: runBatchProbe,
                    children: t('probeStart')
                  }),
                  jsx('button', {
                    type: 'button',
                    className: 'hwb-mini',
                    onClick: () => setProbeOpen(false),
                    children: t('cancel')
                  })
                ]
              })
            ]
          })
        : null,
      jsx('div', { className: 'hwb-note', children: t('memberHint') }),
      rows.map(row => {
        const accountId = String(row.id || '')
        const enterprise = Boolean(row.enterprise) || isEnterpriseAccount(row)
        const balance = row.live_remaining != null ? fmtCredits(row.live_remaining) : '—'
        const checkin = statusOf(checkinRows[accountId])
        const probe = probeRows[accountId]
        return jsxs('div', {
          className: 'hwb-prow',
          'data-active': row.active === true,
          children: [
            jsx('input', {
              type: 'checkbox',
              className: 'hwb-check',
              checked: memberSet.has(accountId),
              disabled: actions.poolMembers.isPending,
              'aria-label': `${t('memberHint')}：${accountName(row)}`,
              onChange: event => void toggleMember(accountId, event.target.checked)
            }),
            jsx('span', {
              className: 'hwb-prow-name',
              children: jsxs('span', {
                children: [
                  accountName(row, accountId),
                  jsx('span', { className: 'hwb-prow-sub', children: `${balance} ${t('creditsShort')}${row.nearest_expiry ? ` · ${expiryText(row.nearest_expiry)}` : ''}` })
                ]
              })
            }),
            enterprise
              ? jsx(Tip, {
                  label: t('enterpriseBlocked'),
                  children: jsx('span', { className: 'hwb-tag', 'data-tone': 'warn', children: t('enterprise') })
                })
              : null,
            row.active ? jsx('span', { className: 'hwb-tag', 'data-tone': 'good', children: t('currentAccount') }) : null,
            checkin
              ? jsx('span', {
                  className: 'hwb-test-result',
                  'data-ok': checkin.tone === 'good',
                  title: checkin.detail,
                  children: checkin.text
                })
              : null,
            probe
              ? jsx('span', {
                  className: 'hwb-test-result',
                  'data-ok': probe.ok === true,
                  title: probe.detail || '',
                  children: `${probe.ok ? '✓' : '✗'} ${probe.ms != null ? `${probe.ms}ms` : ''}`.trim()
                })
              : null,
            jsx(Tip, {
              label: enterprise ? t('enterpriseBlocked') : t('batchCheckin'),
              children: jsx('button', {
                type: 'button',
                className: 'hwb-mini',
                disabled: enterprise || busyCheckin,
                onClick: async () => {
                  try {
                    const result = await actions.poolCheckin.mutateAsync([accountId])
                    const single = (result?.rows || [])[0]
                    if (single) setCheckinRows(previous => ({ ...previous, [accountId]: single }))
                  } catch (error) {
                    actions.notify(`签到失败：${error.message}`, 'error')
                  }
                },
                children: t('checkin')
              })
            }),
            jsx(Tip, {
              label: enterprise
                ? t('enterpriseBlocked')
                : row.active
                  ? t('claim')
                  : t('claimActiveOnly'),
              children: jsx('button', {
                type: 'button',
                className: 'hwb-mini',
                disabled: enterprise || row.active !== true || actions.claimBenefit.isPending,
                onClick: () => void claimFor(accountId),
                children: t('benefits')
              })
            }),
            jsx(Tip, {
              label: hideConfirm === accountId ? t('hideHint') : t('hideAccount'),
              children: jsx('button', {
                type: 'button',
                className: 'hwb-mini',
                'data-confirm': hideConfirm === accountId,
                disabled: actions.hideAccount.isPending,
                onClick: () => hideRow(accountId),
                children: hideConfirm === accountId ? t('confirmHide') : t('hideAccount')
              })
            })
          ]
        }, accountId)
      }),
      rows.length ? null : jsx('div', { className: 'hwb-muted', style: { padding: '0 4px' }, children: t('noAccounts') }),
      jsx('div', { className: 'hwb-note', children: t('hideHint') }),
      (data?.hidden_accounts || []).length
        ? jsxs('div', {
            children: [
              jsx('div', { className: 'hwb-note', children: t('hiddenTitle') }),
              (data.hidden_accounts || []).map(row =>
                jsxs('div', {
                  className: 'hwb-prow',
                  children: [
                    jsx('span', { className: 'hwb-prow-name', children: accountName(row, row.id) }),
                    jsx('button', {
                      type: 'button',
                      className: 'hwb-mini',
                      disabled: actions.unhideAccount.isPending,
                      onClick: () =>
                        actions.unhideAccount.mutate(row.id, {
                          onError: error => actions.notify(`恢复失败：${error.message}`, 'error')
                        }),
                      children: t('restore')
                    })
                  ]
                }, `hidden-${row.id}`)
              )
            ]
          })
        : null
    ]
  })
}

// ── benefits ──────────────────────────────────────────────────────────────────

function BenefitsSection({ ctx, t, pollMs, pool }) {
  const benefits = useBenefits(ctx, true, pollMs)
  const actions = useActions(ctx, t)
  const data = benefits.data
  const enterpriseIds = new Set(
    (pool?.data?.accounts || [])
      .filter(row => row.enterprise === true || isEnterpriseAccount(row))
      .map(row => String(row.id))
  )
  const accounts = data?.accounts || []
  const claimable = accounts.reduce(
    (total, account) => total + (account.items || []).filter(item => item.state === 'claimable').length,
    0
  )

  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-head',
        children: [
          jsx('span', { className: 'hwb-head-title', children: t('benefits') }),
          jsx('span', { className: 'hwb-muted', children: claimable ? `${claimable} 项可领` : t('noBenefits') })
        ]
      }),
      benefits.isLoading && data == null
        ? jsx('div', { className: 'hwb-err', children: jsx(GlyphSpinner, { ariaLabel: t('benefits') }) })
        : null,
      jsx(ErrorLine, { t, label: t('benefits'), error: benefits.error }),
      data && data.ok === false
        ? jsx('div', { className: 'hwb-err', children: `${t('benefits')}${t('loadFailed')}：${data.error || '未知错误'}` })
        : null,
      accounts.map(account => {
        const accountId = String(account.id || '')
        const enterprise = enterpriseIds.has(accountId)
        const items = account.items || []
        return jsxs('div', {
          children: [
            jsxs('div', {
              className: 'hwb-benefit',
              children: [
                jsx('span', { className: 'hwb-prow-name', children: accountName(account, accountId) }),
                account.active ? jsx('span', { className: 'hwb-tag', 'data-tone': 'good', children: t('currentAccount') }) : null,
                enterprise ? jsx('span', { className: 'hwb-tag', 'data-tone': 'warn', children: t('enterprise') }) : null
              ]
            }),
            account.error
              ? jsx('div', { className: 'hwb-note', 'data-tone': 'bad', children: account.error })
              : null,
            items.map(item => {
              const urgent = item.days_left != null && Number(item.days_left) <= 3
              const claimableNow = item.state === 'claimable'
              return jsxs('div', {
                className: 'hwb-benefit',
                children: [
                  jsx('span', { className: 'hwb-benefit-title', title: item.title || '', children: item.title || item.kind }),
                  jsx('span', { className: 'hwb-row-balance', children: item.credits ? `+${fmtCredits(item.credits)}` : '' }),
                  item.state === 'claimed'
                    ? jsx('span', { className: 'hwb-tag', 'data-tone': 'good', children: t('claimed') })
                    : item.state === 'expired'
                      ? jsx('span', { className: 'hwb-tag', children: t('expired') })
                      : null,
                  urgent && claimableNow
                    ? jsx('span', { className: 'hwb-tag', 'data-tone': 'bad', title: item.ends_at || '', children: t('urgent') })
                    : null,
                  jsx(Tip, {
                    label: enterprise
                      ? t('enterpriseBlocked')
                      : account.active
                        ? t('claim')
                        : t('claimActiveOnly'),
                    children: jsx('button', {
                      type: 'button',
                      className: 'hwb-mini',
                      disabled: !claimableNow || enterprise || account.active !== true || actions.claimBenefit.isPending,
                      onClick: () =>
                        actions.claimBenefit.mutate(item.kind, {
                          onError: error => actions.notify(`领取失败：${error.message}`, 'error')
                        }),
                      children: t('claim')
                    })
                  })
                ]
              }, `${accountId}-${item.kind}`)
            })
          ]
        }, `benefit-${accountId}`)
      }),
      accounts.length ? null : jsx('div', { className: 'hwb-muted', style: { padding: '0 4px' }, children: t('noBenefits') }),
      jsx('div', { className: 'hwb-note', children: t('claimActiveOnly') })
    ]
  })
}

// ── per-model settings ────────────────────────────────────────────────────────


/**
 * 成长中心：连签档位与「今日活跃」。
 *
 * 两块都是每账号每天一次的事实，所以这里**没有自动开关**，只有显式按钮：
 * 点亮今日活跃要在该账号的区里真发一条 ACP 对话，花的是积分。
 * 写操作走两步确认（点一次变成「确认」，再点才发），不做单点即发。
 */
function GrowthSection({ ctx, t, pollMs, memberIds }) {
  const [upstream, setUpstream] = useState(false)
  const [pending, setPending] = useState(null)
  const [rows, setRows] = useState(null)

  const query = useQuery({
    queryKey: [ID, 'growth', upstream ? 'upstream' : 'local'],
    queryFn: () => ctx.rest(`/growth/status?upstream=${upstream ? 1 : 0}`),
    // Upstream reads cost two GETs per account, so they poll far slower than
    // the local view.
    refetchInterval: upstream ? Math.max(pollMs, 120_000) : pollMs,
    staleTime: 60_000,
    retry: 1
  })

  const run = useMutation({
    mutationFn: kind => ctx.rest(`/growth/${kind}`, { method: 'POST', body: { ids: memberIds || [] } }),
    onSuccess: result => {
      setRows(result?.rows || [])
      setPending(null)
      query.refetch()
    },
    onError: error => {
      setRows([{ id: 'error', name: t('error'), status: 'failed', message: error.message }])
      setPending(null)
    }
  })

  const accounts = query.data?.accounts || []
  const marks = { done: '✓', activated: '✓', skipped: '–', already_active: '–', failed: '✗' }

  const actionButton = (kind, label, confirmLabel) =>
    jsx(Button, {
      size: 'micro',
      variant: pending === kind ? 'default' : 'ghost',
      disabled: run.isPending || !accounts.length,
      onClick: () => {
        if (pending === kind) run.mutate(kind)
        else setPending(kind)
      },
      children: run.isPending && pending === kind ? '处理中…' : pending === kind ? confirmLabel : label
    })

  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-head',
        children: [
          jsx('span', { className: 'hwb-head-title', children: '成长中心' }),
          jsx(Button, {
            size: 'micro',
            variant: 'ghost',
            onClick: () => setUpstream(value => !value),
            children: upstream ? '只看本地' : '读上游状态'
          })
        ]
      }),
      jsx('div', {
        className: 'hwb-muted',
        children: '每账号每天一次。默认不自动跑：点亮今日活跃会在该账号的区里真发一条对话，花积分。'
      }),
      query.isLoading
        ? jsx('div', { className: 'hwb-muted', children: jsx(GlyphSpinner, { ariaLabel: '成长中心' }) })
        : query.error
          ? jsx('div', { className: 'hwb-err', children: `读取失败：${query.error.message}` })
          : accounts.length === 0
            ? jsx('div', { className: 'hwb-muted', children: '账号池里还没有成员。' })
            : jsxs('div', {
                children: accounts.map(row =>
                  jsx('div', {
                    className: 'hwb-muted',
                    children: query.data?.with_upstream
                      ? row.streak_error
                        ? `${row.name}｜读取失败：${row.streak_error}`
                        : `${row.name}｜连签 ${row.days || 0} 天｜${row.active_today ? '今日活跃' : '今日未活跃'}｜${
                            (row.available || []).length ? `可兑 ${row.available.join(', ')}` : '暂无可兑档位'
                          }`
                      : row.name
                  }, row.id)
                )
              }),
      jsxs('div', {
        className: 'hwb-foot',
        style: { gap: 6 },
        children: [
          actionButton('redeem', '兑换可兑档位', `确认兑换 ${accounts.length} 个账号？`),
          actionButton('activity', '点亮今日活跃', `确认点亮 ${accounts.length} 个账号？`)
        ]
      }),
      rows && rows.length
        ? jsx('div', {
            children: rows.map(row =>
              jsx('div', {
                className: row.status === 'failed' ? 'hwb-err' : 'hwb-muted',
                children: `${marks[row.status] || '?'} ${row.name}｜${row.message || row.status}`
              }, `${row.id}-${row.status}`)
            )
          })
        : null
    ]
  })
}

function ModelSettingsSection({ ctx, t, pollMs, limit, filter }) {
  const settings = useModelSettings(ctx, true, pollMs)
  const actions = useActions(ctx, t)
  const [drafts, setDrafts] = useState({})
  const data = settings.data
  const table = data?.models || {}
  const offRefused = new Set(data?.off_refused || [])
  const verified = new Set(data?.vision_verified || [])
  const text = String(filter || '').trim().toLowerCase()
  const ids = Object.keys(table)
    .filter(id => !text || id.toLowerCase().includes(text) || String(table[id]?.name || '').toLowerCase().includes(text))
    .slice(0, limit || 500)
  const dirty = Object.keys(drafts).length > 0

  const setField = (id, key, value) => {
    setDrafts(previous => ({ ...previous, [id]: { ...(previous[id] || {}), [key]: value } }))
  }

  const save = async () => {
    if (!dirty) return
    try {
      await actions.saveModelSettings.mutateAsync(drafts)
      setDrafts({})
      actions.notify(t('saved'), 'success')
    } catch (error) {
      actions.notify(`${t('save')}${t('loadFailed')}：${error.message}`, 'error')
    }
  }

  const reset = async () => {
    try {
      await actions.resetModelSettings.mutateAsync()
      setDrafts({})
      actions.notify(t('resetDone'), 'success')
    } catch (error) {
      actions.notify(`${t('resetDefaults')}${t('loadFailed')}：${error.message}`, 'error')
    }
  }

  return jsxs('div', {
    children: [
      jsxs('div', {
        className: 'hwb-head',
        children: [
          jsx('span', { className: 'hwb-head-title', children: t('modelSettings') }),
          jsx('button', {
            type: 'button',
            className: 'hwb-mini',
            'data-tone': dirty ? 'accent' : undefined,
            disabled: !dirty || actions.saveModelSettings.isPending,
            onClick: save,
            children: actions.saveModelSettings.isPending ? `${t('save')}…` : t('save')
          }),
          jsx('button', {
            type: 'button',
            className: 'hwb-mini',
            disabled: actions.resetModelSettings.isPending,
            onClick: reset,
            children: t('resetDefaults')
          })
        ]
      }),
      settings.isLoading && data == null
        ? jsx('div', { className: 'hwb-err', children: jsx(GlyphSpinner, { ariaLabel: t('modelSettings') }) })
        : null,
      jsx(ErrorLine, { t, label: t('modelSettings'), error: settings.error }),
      ids.map(id => {
        const row = table[id] || {}
        const draft = drafts[id] || {}
        const ceiling = Number(row.max_input) || 0
        const budgetRaw = draft.context_window !== undefined ? draft.context_window : ''
        const budget = Number(budgetRaw)
        const overCeiling = budgetRaw !== '' && Number.isFinite(budget) && ceiling > 0 && budget > ceiling
        const tiers = Array.isArray(row.reasoning_options) ? row.reasoning_options : []
        const reasoning = draft.default_reasoning !== undefined
          ? draft.default_reasoning
          : row.default_reasoning || ''
        const vision = draft.vision !== undefined ? draft.vision : row.vision === true
        const visionVerified = verified.has(id) || row.vision_verified === true
        const allowOff = draft.allow_off !== undefined ? draft.allow_off : row.allow_off === true
        const offBlocked = offRefused.has(id)
        return jsxs('div', {
          className: 'hwb-mset',
          children: [
            jsxs('div', {
              className: 'hwb-mset-head',
              children: [
                jsx('span', { className: 'hwb-mset-id', title: `${id}${row.name ? ` · ${row.name}` : ''}`, children: id }),
                jsx('span', {
                  className: 'hwb-price',
                  'data-promo': (row.promotions || []).length > 0,
                  children: discountLabel(row, (row.promotions || []).length > 0) || ''
                })
              ]
            }),
            jsxs('div', {
              className: 'hwb-mset-fields',
              children: [
                jsxs('label', {
                  className: 'hwb-field',
                  children: [
                    jsx('span', { children: t('ctxBudget') }),
                    jsx('input', {
                      type: 'number',
                      className: 'hwb-num-input',
                      'data-warn': overCeiling,
                      value: budgetRaw,
                      min: 0,
                      placeholder: ceiling ? `${Math.round(ceiling / 1000)}k` : t('ctxEmpty'),
                      title: t('ctxEmpty'),
                      onChange: event => {
                        const value = event.target.value
                        setField(id, 'context_window', value === '' ? null : Number(value))
                      }
                    }),
                    jsx('span', {
                      children: overCeiling ? `${t('ctxTruncated')} ${ceiling}` : t('ctxEmpty')
                    })
                  ]
                }),
                jsxs('label', {
                  className: 'hwb-field',
                  children: [
                    jsx('span', { children: t('reasoningDefault') }),
                    jsx('select', {
                      className: 'hwb-select',
                      value: reasoning,
                      disabled: tiers.length === 0,
                      onChange: event => setField(id, 'default_reasoning', event.target.value),
                      children: tiers.length
                        ? tiers.map(tier => jsx('option', { value: tier, children: tier }, tier))
                        : jsx('option', { value: '', children: t('reasoningNone') })
                    })
                  ]
                }),
                jsxs('label', {
                  className: 'hwb-field',
                  children: [
                    jsx('span', { children: visionVerified ? t('verified') : t('unverified') }),
                    jsx(Switch, {
                      checked: vision,
                      onCheckedChange: value => setField(id, 'vision', value)
                    }),
                    visionVerified
                      ? null
                      : jsx('span', { title: t('unverifiedHint'), children: t('unverifiedHint') })
                  ]
                }),
                jsxs('label', {
                  className: 'hwb-field',
                  children: [
                    jsx('span', { children: t('offTier') }),
                    jsx(Switch, {
                      checked: offBlocked ? false : allowOff,
                      disabled: offBlocked,
                      onCheckedChange: value => setField(id, 'allow_off', value)
                    }),
                    offBlocked ? jsx('span', { title: t('offRefused'), children: t('offRefused') }) : null
                  ]
                })
              ]
            })
          ]
        }, id)
      }),
      ids.length ? null : jsx('div', { className: 'hwb-muted', style: { padding: '0 4px' }, children: t('noModels') })
    ]
  })
}

// ── import / export ───────────────────────────────────────────────────────────

function ImportExport({ t, pool }) {
  const [preview, setPreview] = useState(null)
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState(null)
  const rows = pool?.data?.accounts || []
  const hidden = pool?.data?.hidden_accounts || []
  // The blob-URL revoke timer, so unmount can cancel it rather than leaving a
  // `blob:` document allocated for the rest of the session.
  const revokeTimer = useRef(null)
  useEffect(() => () => {
    if (revokeTimer.current) clearTimeout(revokeTimer.current)
    revokeTimer.current = null
  }, [])

  const exportList = () => {
    // Masked on purpose: id, nickname, region and backend only. A token in a
    // file the user mails to themselves is a credential leak, not a backup.
    const accounts = [...rows, ...hidden].map(row => ({
      id: String(row.id || ''),
      nickname: accountName(row, row.id),
      region: row.backend === 'global' ? 'global' : 'domestic',
      backend: row.backend === 'global' ? 'global' : 'domestic'
    }))
    const document_ = {
      note: t('exportHint'),
      generated_at: new Date().toISOString(),
      accounts
    }
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')
    const blob = new Blob([JSON.stringify(document_, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `workbuddy-accounts-${stamp}.json`
    document.body.append(link)
    link.click()
    link.remove()
    // Not `setTimeout` with no handle: the timer survives unmount, and this is the one
    // place that creates a `blob:` URL, so a leaked one keeps a credential-free but
    // still allocated document alive. Park it and clear it with the panel.
    if (revokeTimer.current) clearTimeout(revokeTimer.current)
    revokeTimer.current = setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const parseFile = raw => {
    const parsed = JSON.parse(raw)
    const list = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.accounts) ? parsed.accounts : null
    if (!list) throw new Error('文件里没有 accounts 数组')
    const localIds = new Set([...rows, ...hidden].map(row => String(row.id || '')))
    const entries = list.map(item => {
      const id = String(item?.id || '').trim()
      const region = String(item?.region || item?.backend || '').trim().toLowerCase()
      const backend = String(item?.backend || region).trim().toLowerCase()
      const regionOk = region === 'domestic' || region === 'global'
      return {
        id,
        nickname: String(item?.nickname || ''),
        region,
        backend,
        valid: Boolean(id) && regionOk,
        present: localIds.has(id),
        reason: id ? (regionOk ? '' : t('importBadRegion')) : '缺少 id'
      }
    })
    return { entries, valid: entries.filter(entry => entry.valid).length }
  }

  const onFile = async event => {
    const file = event.target.files && event.target.files[0]
    event.target.value = ''
    if (!file) return
    setError(null)
    setConfirmed(false)
    setPreview(null)
    try {
      const raw = await file.text()
      const parsed = parseFile(raw)
      setPreview({ name: file.name, ...parsed })
    } catch (failure) {
      setError(failure.message)
    }
  }

  return jsxs('div', {
    className: 'hwb-ie',
    children: [
      jsxs('div', {
        className: 'hwb-head',
        children: [jsx('span', { className: 'hwb-head-title', children: t('importExport') })]
      }),
      jsxs('div', {
        className: 'hwb-ie-row',
        children: [
          jsx('button', {
            type: 'button',
            className: 'hwb-mini',
            disabled: !rows.length && !hidden.length,
            onClick: exportList,
            children: t('exportAccounts')
          }),
          jsxs('label', {
            className: 'hwb-mini',
            children: [
              t('importAccounts'),
              jsx('input', {
                type: 'file',
                accept: 'application/json,.json',
                style: { display: 'none' },
                onChange: onFile
              })
            ]
          })
        ]
      }),
      jsx('div', { className: 'hwb-note', children: t('exportHint') }),
      jsx('div', { className: 'hwb-note', children: t('importHint') }),
      jsx('div', { className: 'hwb-note', children: t('importNoCredentials') }),
      error ? jsx('div', { className: 'hwb-note', 'data-tone': 'bad', children: error }) : null,
      preview
        ? jsxs('div', {
            children: [
              jsx('div', {
                className: 'hwb-note',
                children: `${t('importPreview')}：${preview.name} · ${preview.valid}/${preview.entries.length} 条区域校验通过`
              }),
              jsx('div', {
                className: 'hwb-ie-list',
                children: preview.entries.map(entry =>
                  jsx('div', {
                    children: `${entry.valid ? '✓' : '✗'} ${entry.id || '—'}${entry.nickname ? ` · ${entry.nickname}` : ''} · ${entry.region || '—'} · ${entry.valid ? (entry.present ? t('importPresent') : t('importMissing')) : entry.reason}`
                  }, `${entry.id}-${entry.region}`)
                )
              }),
              confirmed
                ? jsx('div', {
                    className: 'hwb-note',
                    children: `已核对 ${preview.entries.length} 条：本地已存在 ${preview.entries.filter(entry => entry.valid && entry.present).length} 条、本地缺失 ${preview.entries.filter(entry => entry.valid && !entry.present).length} 条。${t('importNoCredentials')}`
                  })
                : jsxs('div', {
                    className: 'hwb-ie-row',
                    children: [
                      jsx('button', {
                        type: 'button',
                        className: 'hwb-mini',
                        'data-tone': 'accent',
                        onClick: () => setConfirmed(true),
                        children: t('importConfirm')
                      }),
                      jsx('button', {
                        type: 'button',
                        className: 'hwb-mini',
                        onClick: () => {
                          setPreview(null)
                          setConfirmed(false)
                        },
                        children: t('cancel')
                      })
                    ]
                  }),
              jsx('div', { className: 'hwb-note', children: t('importNoCredentials') })
            ]
          })
        : null
    ]
  })
}

// ── status bar ────────────────────────────────────────────────────────────────

function Chip({ ctx }) {
  const t = usePluginI18n(ID)
  const [open, setOpen] = useState(false)
  const [pollMinutes] = usePollMinutes()
  const pollMs = pollMinutes * 60_000
  const status = useStatus(ctx, pollMs)
  const credits = useCredits(ctx, true, pollMs)
  const health = useAccountHealth(ctx, true, pollMs)
  const actions = useActions(ctx, t)
  const data = status.data
  const checkin = data?.checkin || {}
  const live = activeBalance(credits.data)
  const total = data == null ? null : live != null ? live : checkin.ok === false ? null : checkin.total_credits
  const tone = toneFor(data)

  return jsxs(Popover, {
    open,
    onOpenChange: setOpen,
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsx('button', {
          type: 'button',
          className: 'hwb-chip',
          'data-alert': tone === 'bad' || tone === 'warn',
          'aria-label': `${t('title')}: ${total == null ? t('error') : fmtCredits(total)} ${t('creditsUnit')}`,
          children: [
            jsx(StatusDot, { tone }),
            jsx('span', { children: 'WB' }),
            jsx('span', {
              className: 'hwb-chip-amount',
              children: total == null ? '—' : fmtCredits(total)
            }),
            status.isFetching ? jsx(GlyphSpinner, { ariaLabel: t('refresh') }) : null
          ]
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        className: 'hwb-panel',
        'aria-label': t('title'),
        children: jsxs('div', {
          children: [
            // DSH's popover is a credits table and nothing else: a title row, two column
            // headers, one row per account, the read clock. The service block, the settings
            // block and the two action buttons live in the pane, not here — duplicating them
            // made this a second dashboard rather than the balance glance it is for.
            jsxs('div', {
              className: 'hwb-popover-head',
              children: [
                jsx('span', { className: 'hwb-popover-title', children: t('creditsTitle') }),
                jsx('span', { className: 'hwb-foot-spacer' }),
                jsx(Button, {
                  size: 'micro',
                  variant: 'ghost',
                  disabled: credits.isFetching,
                  onClick: () => {
                    credits.refetch()
                    status.refetch()
                    health.refetch()
                  },
                  children: credits.isFetching ? t('refreshing') : t('refresh')
                }),
                jsx(Button, {
                  size: 'micro',
                  variant: 'ghost',
                  'aria-label': t('settingsBtn'),
                  onClick: () => {
                    setOpen(false)
                    host.navigate('/settings?tab=plugins&plugin=hermes-workbuddy-connect')
                  },
                  children: t('settingsBtn')
                })
              ]
            }),
            data == null
              ? jsx('div', { className: 'hwb-err', children: status.error ? `${t('error')}：${status.error.message}` : t('error') })
              : null,
            // No「账号」heading and no `bridge.running` gate: DSH's popover is the table
            // itself, and a balance you cannot read while the service is stopped is exactly
            // backwards — that is when you most want to know how much is left.
            jsx(AccountRows, { status: data, credits: credits.data, actions, t, ctx, health: health.data }),
            // DSH ends the account list with the read clock. Without it a stale balance is
            // indistinguishable from a fresh one, which is the one thing this popover is for.
            jsx('div', {
              className: 'hwb-stamp',
              children: `${t('lastRefresh')} ${stampOf(credits.dataUpdatedAt)}`
            })
          ]
        })
      })
    ]
  })
}

// ── pane ──────────────────────────────────────────────────────────────────────


function WorkbuddyPane({ ctx }) {
  const t = usePluginI18n(ID)
  // The pane renders the card's account pool, not a second summary of it. `plugin.js` L46-56
  // states the rule this follows: a pane is "a door into the card, never a second
  // implementation" — the account table, its batch verbs, the device tier and 更多设置 all
  // already exist in `desktop/ui/card.js`, and the pane used to re-draw a read-only subset
  // that could not act on anything it showed.
  //
  // `initialPanel: 'accounts'` is the pool tab, so opening the pane lands on 账号池 directly.
  if (typeof WORKBUDDY_CARD_UI !== 'undefined' && WORKBUDDY_CARD_UI && WORKBUDDY_CARD_UI.mountCard) {
    // Same locale derivation as the settings page: this runs outside a component, so
    // `usePluginI18n` is not available.
    const locale = (typeof navigator !== 'undefined' && navigator.language) || 'zh'
    return jsx(WorkBuddyCardHost, { ctx, locale, paneOnly: true })
  }
  // An unbundled copy (no `WORKBUDDY_CARD_UI`) has no card to mount. Say so instead of
  // rendering the old summary: a pane that silently shows a different, stale surface is
  // harder to diagnose than one that names the missing bundle.
  return jsx('div', { className: 'hwb-pane' },
    jsx('div', { className: 'hwb-pane-head' },
      jsx(StatusDot, { tone: 'warn' }),
      jsx('span', { className: 'hwb-pane-head-title', children: t('openPane') })),
    jsx('div', { className: 'hwb-pane-body' },
      jsx('div', { className: 'hwb-section' },
        jsx('div', {
          className: 'hwb-muted',
          children: 'UI bundle missing — run scripts/sync_plugin.py and restart Hermes.',
        }))),
    jsx('div', { className: 'hwb-foot' },
      jsx('span', { className: 'hwb-foot-spacer' }),
      jsx(Button, {
        size: 'micro',
        variant: 'ghost',
        onClick: () => {
          try {
            host.navigate('/settings?tab=plugins&plugin=hermes-workbuddy-connect')
          } catch (error) {
            host.notify(String((error && error.message) || error), 'error')
          }
        },
        children: t('settingsPage'),
      })))
}

// ── settings page ─────────────────────────────────────────────────────────────

function DiagnosticsPage({ ctx }) {
  const t = usePluginI18n(ID)
  const [pollMinutes] = usePollMinutes()
  const pollMs = pollMinutes * 60_000
  const info = useQuery({
    queryKey: [ID, 'diagnostics'],
    queryFn: () => ctx.rest('/diagnostics'),
    refetchInterval: pollMs,
    staleTime: Math.min(60_000, pollMs),
    retry: 1
  })
  const credits = useCredits(ctx, true, pollMs)
  const actions = useActions(ctx, t)
  const status = useStatus(ctx, pollMs)
  const pool = usePool(ctx, true, pollMs)
  const bridge = runtimeOf(status.data)
  const data = info.data || {}

  return jsxs('div', {
    className: 'hwb-pane',
    children: [
      jsxs('div', {
        className: 'hwb-pane-body',
        children: [
          jsxs('div', {
            className: 'hwb-section',
            children: [
              jsx('div', { className: 'hwb-head', children: jsx('span', { className: 'hwb-head-title', children: t('bridge') }) }),
              jsxs('div', {
                className: 'hwb-muted',
                children: [
                  `${bridge.running ? t('running') : t('stopped')} · ${data.base_url || ''}`,
                  jsx('br', {}),
                  `${t('backend')}: ${backendLabel(bridge.backend)} · ${bridge.models ?? 0} ${t('models')}`,
                  jsx('br', {}),
                  `uv: ${data.uv || '—'}`,
                  jsx('br', {}),
                  `accounts: ${data.accounts_dir || '—'}`,
                  jsx('br', {}),
                  `provider: ${data.provider_dir || '—'}`
                ]
              })
            ]
          }),
          jsxs('div', {
            className: 'hwb-section',
            children: [
              jsx('div', { className: 'hwb-head', children: jsx('span', { className: 'hwb-head-title', children: t('accounts') }) }),
              jsx(CreditsLine, { status: status.data, credits: credits.data, t }),
              jsx(AccountRows, { status: status.data, credits: credits.data, actions, t, ctx })
            ]
          }),
          jsx('div', {
            className: 'hwb-section',
            children: jsx(PoolSection, { ctx, t, pollMs })
          }),
          jsx('div', {
            className: 'hwb-section',
            children: jsx(BenefitsSection, { ctx, t, pollMs, pool })
          }),
          jsx('div', {
            className: 'hwb-section',
            children: jsx(GrowthSection, { ctx, t, pollMs, memberIds: pool?.data?.members })
          }),
          jsxs('div', {
            className: 'hwb-section',
            children: [
              jsx(SettingRows, { status: status.data, actions, t }),
              jsx(ModelSettingsSection, { ctx, t, pollMs, limit: 500 })
            ]
          }),
          jsxs('div', {
            className: 'hwb-section',
            children: [jsx(ImportExport, { t, pool })]
          }),
          jsxs('div', {
            className: 'hwb-section',
            children: [
              jsx('div', { className: 'hwb-head', children: jsx('span', { className: 'hwb-head-title', children: t('diagnostics') }) }),
              jsx('pre', {
                className: 'hwb-muted',
                style: { whiteSpace: 'pre-wrap', margin: 0, fontSize: 11 },
                children: JSON.stringify(data.overrides || {}, null, 1)
              })
            ]
          })
        ]
      }),
      jsxs('div', {
        className: 'hwb-foot',
        children: [
          jsx(Button, {
            size: 'micro',
            variant: 'ghost',
            onClick: () => void info.refetch(),
            children: t('refresh')
          }),
          jsx('span', { className: 'hwb-foot-spacer' }),
          jsx(Button, {
            size: 'micro',
            variant: 'ghost',
            disabled: actions.bridgeAction.isPending,
            onClick: () => actions.bridgeAction.mutate(bridge.running ? 'restart' : 'start'),
            children: bridge.running ? t('restart') : t('start')
          })
        ]
      })
    ]
  })
}

// ── plugin ────────────────────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'WorkBuddy',
  description: 'WorkBuddy credits, accounts, check-in and models in the status bar and a pane.',
  defaultEnabled: true,
  register(ctx) {
    // A packaged build has no readable console: every step reports itself to
    // our own backend so a failure here can be diagnosed from the outside.
    const steps = []
    const report = (status, extra) => {
      try {
        // `void` alone does not catch a rejection: `ctx.rest` returns a promise, so a
        // backend that is down turned this self-report into an unhandled rejection —
        // in the one code path that exists to explain a failed registration. The
        // report is best-effort, so swallow its failure explicitly.
        Promise.resolve(ctx.rest('/desktop-report', {
          method: 'POST',
          body: { status, version: '0.33.0', origin: 'desktop-half', contributions: steps, ...extra }
        })).catch(() => {})
      } catch {
        /* reporting must never break the card */
      }
    }

    try {
      ctx.i18n.register({ en: EN, zh: ZH, 'zh-hant': ZH_HANT })
      steps.push('i18n')

      const style = document.createElement('style')
      style.textContent = CSS
      document.head.append(style)
      ctx.onDispose(() => style.remove())
      steps.push('style')

      ctx.registerMany([
      {
        id: 'chip',
        area: STATUSBAR_AREAS.right,
        order: 118,
        render: () => jsx(Chip, { ctx })
      },
      {
        // The pane IS the account pool. Upstream's 账号池 page is one long card of
        // checkboxes, batch verbs and preferences; the old read-only summary here showed
        // balances and a health line but no way to act, so every change meant opening the
        // settings page. 560px is the width the pool table needs: its three-line rows are
        // laid out with a `@container (max-width:620px)` rule that stacks them vertically
        // below that, which is not the layout the page is designed around.
        id: 'pane',
        area: PANES_AREA,
        // The label stays WorkBuddy: it names the PLUGIN, and the pane is that plugin's
        // panel. The pane's CONTENT is the account pool — renaming the tab to 账号池 would
        // have said the pool is the whole plugin, and there are still eight other tabs.
        title: 'WorkBuddy',
        // NO ✕ on this tab. The host treats Close on a single-pane plugin as
        // "switch the whole plugin off" (store.ts: closing the last pane of a
        // plugin calls setPluginEnabled(false)), and this plugin ships ONE pane —
        // so an accidental ✕ here did not close a panel, it unregistered the
        // status-bar chip, the ⌘K commands and the settings page too, with
        // nothing on screen explaining why. `hideOnly` is the host's own chrome
        // for exactly this: the tab is shown/hidden (zone menu, ⌘K) and never
        // closed. Only reachable from here: the host has no way to tell a
        // plugin's pane is its last one until it is too late.
        data: { placement: 'right', width: '560px', hideOnly: true },
        render: () => jsx(WorkbuddyPane, { ctx })
      },
      {
        id: 'checkin',
        area: PALETTE_AREA,
        data: {
          id: 'workbuddy.checkin',
          label: 'WorkBuddy: 今日签到',
          keywords: ['workbuddy', 'checkin', '签到', '积分'],
          run: () => {
            // `void` does not catch: a rejected POST here left the palette command
            // silently doing nothing, with no toast and no refresh. Both commands are
            // user-visible actions, so both paths report.
            Promise.resolve(ctx.rest('/checkin', { method: 'POST' })).then(result => {
              queryClient.invalidateQueries({ queryKey: [ID] })
              host.notify({
                kind: result?.ok ? 'success' : 'error',
                message: result?.ok
                  ? `WorkBuddy 已签到 +${fmtCredits(result.today_credit)} 积分`
                  : `WorkBuddy 签到失败：${result?.error || '未知错误'}`
              })
            }).catch(error => {
              host.notify({
                kind: 'error',
                message: `WorkBuddy 签到失败：${(error && error.message) || error}`
              })
            })
          }
        }
      },
      {
        id: 'restart',
        area: PALETTE_AREA,
        data: {
          id: 'workbuddy.bridge.restart',
          label: 'WorkBuddy: 重启服务',
          keywords: ['workbuddy', 'service', 'restart', '服务'],
          run: () => {
            Promise.resolve(ctx.rest('/service', { method: 'POST', body: { action: 'restart' } })).then(result => {
              queryClient.invalidateQueries({ queryKey: [ID] })
              host.notify({
                kind: result?.ok ? 'success' : 'error',
                message: result?.result?.detail || '服务已重启'
              })
            }).catch(error => {
              host.notify({
                kind: 'error',
                message: `WorkBuddy 重启失败：${(error && error.message) || error}`
              })
            })
          }
        }
      }
    ])
      steps.push('contributions')

      if (typeof ctx.registerSettingsPage === 'function') {
        // ONE page, not two. The ported card is the page; the older diagnostics
        // view stays as the fallback for the repo copy, where the bundle (and so
        // WORKBUDDY_CARD_UI) does not exist.
        const locale = (typeof navigator !== 'undefined' && navigator.language) || 'zh'
        // ONE page, no sub-entries. The four children (设置 / 账号 / 模型 / 诊断) were
        // removed at the owner's request: each was a DOOR into the same card at a
        // different tab, so the sidebar repeated the card's own tab bar one level up and
        // made the plugin look like a four-section settings tree. The card already
        // navigates; the rail only needs to open it.
        ctx.registerSettingsPage({
          id: 'workbuddy',
          title: 'WorkBuddy',
          icon: 'pulse',
          order: 0,
          render: () => (typeof WORKBUDDY_CARD_UI !== 'undefined'
            ? jsx(WorkBuddyCardHost, { ctx, locale, initialPanel: 'accounts' })
            : jsx(DiagnosticsPage, { ctx })),
        })
        steps.push(typeof WORKBUDDY_CARD_UI !== 'undefined' ? 'settings-card' : 'settings-page')
      }

      report('ok')
    } catch (error) {
      report('error', {
        error: String((error && error.message) || error),
        stack: String((error && error.stack) || '').slice(0, 1200)
      })
      throw error
    }
  }
}
