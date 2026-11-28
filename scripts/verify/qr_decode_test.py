"""终极判定：把 qr.js 画出的矩阵渲染成 PNG，用 OpenCV 的 QRCodeDetector 扫码。

矩阵逐位比对能告诉我「哪里不一样」，但用户关心的是「能不能扫出来」。
两者都成立才算对：解码内容必须与原文完全一致。
"""
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

# Resolved from this file, not hardcoded: the repo moved once already and every absolute
# path baked into a probe went stale the same afternoon.
QR_JS = Path(__file__).resolve().parents[2] / "desktop" / "ui" / "qr.js"

CASES = [
    "HELLO",
    "https://example.test/auth/abc",
    "https://open.workbuddy.cn/oauth/authorize?client_id=wb-desktop&state=8f3a2e1c9b&redirect_uri=https%3A%2F%2F127.0.0.1%3A8791%2Fcallback",
    "中文测试 https://example.test/qr",
    "x" * 120,
    "y" * 200,
]

# 用 node 取矩阵。写临时 .mjs 而不是 -e：Windows 上 -e 的基准目录是当前目录，
# file:/// 解析会因为盘符大小写差异报 MODULE_NOT_FOUND。
import tempfile
import os

script = """
import { encodeQr } from 'file:///%s';
const cases = %s;
const out = cases.map((text) => {
  const { size, modules } = encodeQr(text);
  return { text, size, rows: modules.map((r) => r.join('')) };
});
console.log(JSON.stringify(out));
""" % (QR_JS.as_posix(), json.dumps(CASES))

tmp = os.path.join(tempfile.gettempdir(), "qr_render_probe.mjs")
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(script)

raw = subprocess.run(
    ["node", tmp],
    capture_output=True, text=True, encoding="utf-8",
)
if raw.returncode != 0:
    print("node 失败:", raw.stderr[:800])
    sys.exit(1)

results = json.loads(raw.stdout)
detector = cv2.QRCodeDetector()

ok = 0
for item in results:
    text, size, rows = item["text"], item["size"], item["rows"]
    scale, quiet = 8, 4
    dim = (size + quiet * 2) * scale
    img = np.full((dim, dim), 255, dtype=np.uint8)
    for r in range(size):
        for c in range(size):
            if rows[r][c] == "1":
                y0 = (r + quiet) * scale
                x0 = (c + quiet) * scale
                img[y0:y0 + scale, x0:x0 + scale] = 0

    decoded, _, _ = detector.detectAndDecode(img)
    good = decoded == text
    if good:
        ok += 1
    label = text if len(text) <= 40 else text[:37] + "…"
    print(f"{'✅' if good else '❌'} v{(size-17)//4} {size}x{size}  {label!r}")
    if not good:
        print(f"     解码得到: {decoded[:80]!r}")

print()
print(f"{ok}/{len(results)} 个用例扫码解码与原文完全一致")
sys.exit(0 if ok == len(results) else 1)
