# 非目标：Hermes 不提供接口的那部分（路 B 原则）

本插件按 **Hermes 的 API 重写**，不托管 DSH 运行时。因此上游有、而这里做不到的东西，
不是"还没做"，而是**宿主不给接口**。这份清单是为了让这个区别可查，而不是靠记忆。

判断依据：上游 `src/client/` 38 个文件里，凡 `import from '@deepseek-ai/dsh-client-*'`
且依赖插槽/通知链的，都归入此类。

| 上游文件 | 行数 | 依赖什么 | Hermes 侧状况 |
|---|---|---|---|
| `WorkBuddyModelLabel.tsx` | 720 | `ctx.slots`（模型选择器座位） | 插件只能贡献状态栏、面板、设置页、命令面板，**没有模型选择器插槽** |
| `model-label-seat.ts` | 198 | 同上 | 同上 |
| `ComposerCreditsGate.tsx` | 198 | composer 插槽 | 没有 composer 扩展点 |
| `BusyOverlay.tsx` | 75 | 全屏遮罩插槽 | 没有遮罩扩展点 |
| `busy-icon.tsx` | 248 | 状态栏图标座位 | 有状态栏 chip，但没有逐模型 busy 图标的位置 |
| `WorkBuddyQuotaNotice.tsx` | 143 | 宿主通知链（`shell.quota-notice`） | 没有可注册的通知链 |
| `settings-jump.ts` | 318 | DSH 设置页导航 | Hermes 的设置页由应用自己渲染，插件不能跳转 |

合计 **1,900 行**，占上游界面 20,863 行的 **9%**。

## 对应的等价物（不是缺失，是换了位置）

| 上游能力 | 这里的做法 |
|---|---|
| composer 下方的积分挂件 | `mountComposerPopover()`——同一份数据，渲染在插件自己的面板里 |
| 模型选择器上的「新」标记 | 模型 tab 的 `新` 徽章（同一份 `roster_seen` 数据） |
| busy 遮罩 | 诊断 tab 的用量折线 + `shim-events.jsonl` 的实时速度 |
| 额度提示 | 请求失败时 shim 返回的 `friendly` 文案里已包含额度原因 |

## 另外两个确实"可做但没做"的

| 项 | 说明 |
|---|---|
| `ndjson.ts` (60 行) | NDJSON 流解析。我们直连上游是 SSE，用不到这个解析器；补它只是为了行数对齐 |
| 像素级逐屏复刻 | CSS 已逐字节复制，DOM 关键块已对齐；逐屏截图对比未做 |

## 结论

界面功能对等度 **76%**，其中 **9% 是宿主限制**（本文件）、其余是像素层与这两个小项。
后端功能对等度 **≈95%**（48/54 等价、0 缺失、1 部分、5 不适用）。
