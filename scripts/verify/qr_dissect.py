"""从 segno 的矩阵反解出数据位流，判断差异出在「码字」还是「摆放」。

思路：把矩阵里每个非功能模块按 ZigZag 顺序读出来、去掉掩码，得到 26 个码字（v1 M 级：
16 数据 + 10 纠错）。再与我这边算的码字对比：
  - 码字相同 → 我的摆放（扫描顺序/功能模块判定）有问题
  - 码字不同 → 我的位流/RS 纠错有问题
这比盯着矩阵猜要快得多。
"""
import json
import segno

DATA_CW = [-1, 16, 28, 44, 64, 86, 108, 124, 154, 182, 216]
EC_CW = [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26]
BLOCKS = [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5]
ALIGN = [[], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
         [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]]


def function_mask(version):
    """返回 size×size 的布尔表：True 表示该位置是功能模块（不携带数据）。"""
    size = version * 4 + 17
    fn = [[False] * size for _ in range(size)]

    def mark(x, y):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = x + dx, y + dy
                if 0 <= xx < size and 0 <= yy < size:
                    fn[yy][xx] = True

    mark(3, 3)
    mark(size - 4, 3)
    mark(3, size - 4)

    for c in range(size):
        fn[6][c] = True
        fn[c][6] = True

    centers = ALIGN[version]
    for i, cx in enumerate(centers):
        for j, cy in enumerate(centers):
            corner = (i == 0 and j == 0) or (i == 0 and j == len(centers) - 1) \
                or (i == len(centers) - 1 and j == 0)
            if corner:
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    fn[cy + dy][cx + dx] = True

    # 格式信息
    for i in range(9):
        if i != 6:
            fn[i][8] = True
            fn[8][i] = True
    fn[8][6] = True
    fn[6][8] = True
    for i in range(8):
        fn[8][size - 1 - i] = True
        fn[size - 1 - i][8] = True

    # 版本信息
    if version >= 7:
        for i in range(18):
            a = size - 11 + (i % 3)
            b = i // 3
            fn[b][a] = True
            fn[a][b] = True

    return fn


def read_codewords(modules, version):
    size = version * 4 + 17
    fn = function_mask(version)
    bits = []
    pair_index = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right -= 1
        upward = pair_index % 2 == 0
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if upward else vert
                if fn[y][x]:
                    continue
                bits.append((modules[y][x], x, y))
        right -= 2
        pair_index += 1

    # 去掩码 0
    plain = []
    for value, x, y in bits:
        plain.append(value ^ (1 if (x + y) % 2 == 0 else 0))

    cw = []
    for i in range(0, len(plain) - 7, 8):
        byte = 0
        for b in plain[i:i + 8]:
            byte = (byte << 1) | b
        cw.append(byte)
    return cw


def mine_codewords(text, version):
    """复算我实现里的位流 + RS，纯 Python 重写以便对照。"""
    data_cap = DATA_CW[version]
    raw = text.encode("utf-8")
    bits = []
    def push(v, n):
        for i in range(n - 1, -1, -1):
            bits.append((v >> i) & 1)
    push(0b0100, 4)
    push(len(raw), 8 if version <= 9 else 16)
    for b in raw:
        push(b, 8)
    cap_bits = data_cap * 8
    push(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    cw = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        cw.append(byte)
    pad = 0
    while len(cw) < data_cap:
        cw.append(0xEC if pad % 2 == 0 else 0x11)
        pad += 1

    # RS
    EXP = [0] * 512
    LOG = [0] * 256
    x = 1
    for i in range(255):
        EXP[i] = x
        LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11d
    for i in range(255, 512):
        EXP[i] = EXP[i - 255]

    def mul(a, b):
        if a == 0 or b == 0:
            return 0
        return EXP[LOG[a] + LOG[b]]

    ec_len = EC_CW[version]
    blocks = BLOCKS[version]
    divisor = [0] * ec_len
    divisor[-1] = 1
    root = 1
    for _ in range(ec_len):
        for j in range(len(divisor)):
            divisor[j] = mul(divisor[j], root)
            if j + 1 < len(divisor):
                divisor[j] ^= divisor[j + 1]
        root = mul(root, 2)

    short = data_cap // blocks
    num_long = data_cap % blocks
    data_blocks = []
    off = 0
    for i in range(blocks):
        ln = short + (1 if i >= blocks - num_long else 0)
        data_blocks.append(cw[off:off + ln])
        off += ln

    ec_blocks = []
    for blk in data_blocks:
        rem = [0] * ec_len
        for byte in blk:
            factor = byte ^ rem[0]
            rem = rem[1:] + [0]
            for i in range(ec_len):
                rem[i] ^= mul(divisor[i], factor)
        ec_blocks.append(rem)

    out = []
    for i in range(max(len(b) for b in data_blocks)):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            out.append(blk[i])
    return out


cases = [json.loads(l) for l in open("qr_js.json", encoding="utf-8") if l.strip()]
for case in cases:
    text, size = case["text"], case["size"]
    version = (size - 17) // 4
    mine_matrix = [[int(ch) for ch in row] for row in case["rows"]]

    ref = segno.make(text, error="m", version=version, mask=0, mode="byte",
                     boost_error=False)
    ref_matrix = [[1 if m else 0 for m in row] for row in ref.matrix]

    ref_cw = read_codewords(ref_matrix, version)
    my_cw = mine_codewords(text, version)
    my_cw_from_matrix = read_codewords(mine_matrix, version)

    print(f"--- v{version} {text[:34]!r}")
    print(f"  期望码字({len(my_cw)}): {[f'{c:02x}' for c in my_cw[:8]]} …")
    print(f"  segno 反解({len(ref_cw)}): {[f'{c:02x}' for c in ref_cw[:8]]} …")
    print(f"  我的矩阵反解({len(my_cw_from_matrix)}): {[f'{c:02x}' for c in my_cw_from_matrix[:8]]} …")
    print(f"  我的码字 == 期望: {my_cw == ref_cw}")
    print(f"  我的矩阵 == segno: {mine_matrix == ref_matrix}")
