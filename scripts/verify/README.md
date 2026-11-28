# scripts/verify — 可复跑的验证探针

这些脚本不是单元测试，而是**针对真实产物的端到端验证**。它们原本散落在调试用的 scratch 目录里，
现在归档到这里，路径全部相对脚本自身解析，仓库搬动后仍然可跑。

## 为什么单独放，不进 tests/

`tests/` 跑的是纯逻辑；这几个脚本要拉起 Node、渲染真实 `card.js`、或者用 OpenCV 去扫真实像素。
跑得慢，依赖也多（`opencv-python`、`numpy`、`segno`、Node ≥ 18），不适合塞进 `pytest` 的默认路径。

## 脚本

### `qr_decode_test.py`

**这是二维码功能的权威判据。** 把 `desktop/ui/qr.js` 画出的矩阵渲染成 PNG，再用 OpenCV 的
`QRCodeDetector` 真扫一遍，解码内容必须与原文逐字一致。

矩阵逐位比对能告诉你「哪里不一样」，但用户关心的是「能不能扫出来」。可扫性才是验收标准。

```bash
python scripts/verify/qr_decode_test.py    # 期望 6/6
```

依赖：`opencv-python`、`numpy`。

### `sort_probe.mjs`

手动排序 / 扫码登录 / 导出导入的端到端探针。与 `desktop/ui/pool_preview.html` 的关键差别：
这里的 `ctx` 是**有状态**的 —— `/pool/manual-order` 会真的改 `orderMode` 并重排账号，
所以能验证「点了手动排序之后界面变成什么样」，而不只是「请求发没发出去」。

```bash
node scripts/verify/sort_probe.mjs
```

它会打印每个阶段的行徽标、↑↓ 箭头数量、账号顺序，可肉眼核对：

| 阶段 | 期望 |
| --- | --- |
| 初始 | 徽标全是「自动排序」，0 个箭头 |
| 切手动 | 徽标变「第 1~4 位」，8 个箭头 |
| 点第 1 行 ↓ | 前两行交换 |
| 点第 2 行 ↑ | 还原 |
| 切回自动 | 箭头消失 |

### `qr_compare.py` / `qr_dissect.py`

调试期的**深度分析工具**，不是验收测试。它们逐位比对 `qr.js` 的矩阵与 `segno` 的参考实现，
报告哪些模块不同。

注意：它们报告「不一致」是**预期内**的 —— 两者可能选了不同的 mask 模式，而不同 mask 都能被标准
扫码器解出。**判断能不能用请跑 `qr_decode_test.py`**，那才是硬标准。

```bash
python scripts/verify/qr_compare.py       # 读同目录的 qr_js.json
python scripts/verify/qr_dissect.py
```

依赖：`segno`（`python -m pip install segno`）。

`qr_js.json` 是 `qr.js` 输出的矩阵快照（6 个用例），作为这两个脚本的固定输入。

## 一个已知坑

`card.js` 里 `import { qrPath } from './qr.js'`。任何把 `card.js` 复制到临时目录再加载的脚本，
**必须连 `qr.js` 一起复制**，否则报 `ERR_MODULE_NOT_FOUND` —— 这个坑在
`scripts/sync_plugin.py` 的 `UI_BUNDLE` 里也踩过一次（漏了 `qr.js`，打包后 `qrPath` 变成未定义）。
