"""把 qr.js 的输出与 segno 逐模块比对。

不比对「看起来对」——只比对每一个模块的值。定位图形、时序线、格式信息、掩码、纠错码
任何一处写错，在屏幕上都是一张能看的图，但扫不出来。所以必须逐位核对。
"""
import json
import segno

cases = [json.loads(line) for line in open("qr_js.json", encoding="utf-8") if line.strip()]

failures = []
for case in cases:
    text = case["text"]
    size = case["size"]
    rows = case["rows"]

    # segno 默认会自己选版本和掩码；这里必须固定成我实现的配置：M 级、掩码 0。
    # 用 byte 模式 + 同一个版本，才能一比一比较。
    version = (size - 17) // 4
    ref = segno.make(text, error="m", version=version, mask=0, mode="byte", boost_error=False)
    ref_rows = ["".join("1" if m else "0" for m in row) for row in ref.matrix]

    if len(ref_rows) != size:
        failures.append(f"{text[:30]}: segno 尺寸 {len(ref_rows)} != {size}")
        continue

    diffs = []
    for r in range(size):
        for c in range(size):
            if ref_rows[r][c] != rows[r][c]:
                diffs.append((r, c, ref_rows[r][c], rows[r][c]))

    label = f"v{version} {size}x{size} {text[:40]!r}"
    if diffs:
        failures.append(f"{label}: {len(diffs)} 个模块不同，首例 {diffs[0]}")
        # 打印出错行列，便于判断是哪个功能区写错了
        rows_hit = sorted({d[0] for d in diffs})
        cols_hit = sorted({d[1] for d in diffs})
        failures.append(f"    出错行 {rows_hit[:12]} 出错列 {cols_hit[:12]}")
    else:
        print(f"OK  {label}  ({size*size} 个模块完全一致)")

print()
if failures:
    print("=== 失败 ===")
    for f in failures:
        print(f)
    raise SystemExit(1)
print(f"全部 {len(cases)} 个用例逐模块一致")
