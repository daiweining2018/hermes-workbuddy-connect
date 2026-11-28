// 纯 JS 二维码编码器（字节模式，纠错级别 M，掩码 0，版本 1-10）。
//
// 为什么自己写：插件沙箱只允许 import `@hermes/plugin-sdk`、`react`、`react/jsx-runtime`，
// 拿不到任何二维码库；后端也没装 segno/qrcode。而「扫码登录」的关键就是那张码——只给一条
// URL 让用户复制粘贴，和扫码是两件事。
//
// 正确性不能靠肉眼。定位图形、时序线、格式信息、掩码、RS 纠错码任何一处写错，屏幕上都是
// 一张「看着像二维码」的图，只是扫不出来。所以 `qr_compare.py` 把它与 segno 逐模块比对。
//
// 参数表（ISO/IEC 18004 表 9）：
//   DATA_CW_M   = 总数据码字数
//   EC_CW_M     = 每块纠错码字数
//   BLOCKS_M    = 块数

const DATA_CW_M = [-1, 16, 28, 44, 64, 86, 108, 124, 154, 182, 216];
const EC_CW_M = [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26];
const BLOCKS_M = [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5];

const ALIGN = [
  [], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
  [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
];

// GF(256)，本原多项式 0x11d。
const EXP = new Array(512);
const LOG = new Array(256);
(function buildLogTables() {
  let x = 1;
  for (let i = 0; i < 255; i += 1) {
    EXP[i] = x;
    LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i += 1) EXP[i] = EXP[i - 255];
}());

function gfMul(a, b) {
  if (a === 0 || b === 0) return 0;
  return EXP[LOG[a] + LOG[b]];
}

// 生成多项式 ∏(x - a^i)，i = 0..degree-1。返回 degree 个系数（不含首项 1）。
function rsDivisor(degree) {
  const result = new Array(degree).fill(0);
  result[degree - 1] = 1;
  let root = 1;
  for (let i = 0; i < degree; i += 1) {
    for (let j = 0; j < result.length; j += 1) {
      result[j] = gfMul(result[j], root);
      if (j + 1 < result.length) result[j] ^= result[j + 1];
    }
    root = gfMul(root, 0x02);
  }
  return result;
}

function rsRemainder(data, divisor) {
  const result = new Array(divisor.length).fill(0);
  for (const byte of data) {
    const factor = byte ^ result[0];
    result.shift();
    result.push(0);
    for (let i = 0; i < divisor.length; i += 1) {
      result[i] ^= gfMul(divisor[i], factor);
    }
  }
  return result;
}

function utf8Bytes(text) {
  const out = [];
  for (const ch of text) {
    const cp = ch.codePointAt(0);
    if (cp < 0x80) out.push(cp);
    else if (cp < 0x800) out.push(0xc0 | (cp >> 6), 0x80 | (cp & 0x3f));
    else if (cp < 0x10000) {
      out.push(0xe0 | (cp >> 12), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
    } else {
      out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f),
        0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
    }
  }
  return out;
}

function pickVersion(byteLen) {
  for (let v = 1; v <= 10; v += 1) {
    const capacityBits = DATA_CW_M[v] * 8;
    const headerBits = 4 + (v <= 9 ? 8 : 16);
    if (headerBits + byteLen * 8 <= capacityBits) return v;
  }
  return -1;
}

function buildMatrix(version, codewords) {
  const size = version * 4 + 17;
  const modules = Array.from({ length: size }, () => new Array(size).fill(0));
  const isFunction = Array.from({ length: size }, () => new Array(size).fill(false));

  const set = (x, y, dark) => {
    if (x < 0 || y < 0 || x >= size || y >= size) return;
    modules[y][x] = dark ? 1 : 0;
    isFunction[y][x] = true;
  };
  const bit = (value, index) => (value >> index) & 1;

  const drawFinder = (cx, cy) => {
    for (let dy = -4; dy <= 4; dy += 1) {
      for (let dx = -4; dx <= 4; dx += 1) {
        const dist = Math.max(Math.abs(dx), Math.abs(dy));
        set(cx + dx, cy + dy, dist !== 2 && dist !== 4);
      }
    }
  };

  const drawAlignment = (cx, cy) => {
    for (let dy = -2; dy <= 2; dy += 1) {
      for (let dx = -2; dx <= 2; dx += 1) {
        set(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
      }
    }
  };

  // 格式信息（15 位）：M 级 formatBits = 00，掩码 0 → 数据 00000。
  const drawFormatBits = (mask) => {
    const data = (0b00 << 3) | mask;
    let rem = data;
    for (let i = 0; i < 10; i += 1) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
    const bits = ((data << 10) | rem) ^ 0x5412;

    // 第一份：左上角，沿第 8 行与第 8 列
    for (let i = 0; i <= 5; i += 1) set(8, i, bit(bits, i) !== 0);
    set(8, 7, bit(bits, 6) !== 0);
    set(8, 8, bit(bits, 7) !== 0);
    set(7, 8, bit(bits, 8) !== 0);
    for (let i = 9; i <= 14; i += 1) set(14 - i, 8, bit(bits, i) !== 0);

    // 第二份：右上角（第 8 行）与左下角（第 8 列）
    for (let i = 0; i <= 7; i += 1) set(size - 1 - i, 8, bit(bits, i) !== 0);
    for (let i = 8; i <= 14; i += 1) set(8, size - 15 + i, bit(bits, i) !== 0);

    // 固定暗模块
    set(8, size - 8, true);
  };

  // 时序图形
  for (let i = 0; i < size; i += 1) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }

  drawFinder(3, 3);
  drawFinder(size - 4, 3);
  drawFinder(3, size - 4);

  const centers = ALIGN[version];
  for (let i = 0; i < centers.length; i += 1) {
    for (let j = 0; j < centers.length; j += 1) {
      const corner = (i === 0 && j === 0)
        || (i === 0 && j === centers.length - 1)
        || (i === centers.length - 1 && j === 0);
      if (!corner) drawAlignment(centers[i], centers[j]);
    }
  }

  // 先占位，让数据区跳过格式信息所在位置；掩码固定为 0，所以内容不会变。
  drawFormatBits(0);

  // 版本信息（版本 >= 7）：18 位 BCH(18,6)
  if (version >= 7) {
    let rem = version;
    for (let i = 0; i < 12; i += 1) rem = (rem << 1) ^ ((rem >> 11) * 0x1f25);
    const bits = (version << 12) | rem;
    for (let i = 0; i < 18; i += 1) {
      const a = size - 11 + (i % 3);
      const b = Math.floor(i / 3);
      const v = bit(bits, i) !== 0;
      set(a, b, v);
      set(b, a, v);
    }
  }

  // 数据区：从右下角起，每两列一组，蛇形上下。函数模块一律跳过。
  //
  // 方向必须由「第几对列」决定，而不是由列号本身算：一旦跳过第 6 列的时序线，列号就
  // 不再与配对序号对齐，用列号推方向会让之后每一对的上下颠倒（表现为第 0 行对、往下全错）。
  const totalBits = codewords.length * 8;
  let index = 0;
  let pairIndex = 0;
  for (let right = size - 1; right >= 1; right -= 2, pairIndex += 1) {
    if (right === 6) right = 5;   // 第 6 列整列是时序线，整对左移一格
    const upward = pairIndex % 2 === 0;
    for (let vert = 0; vert < size; vert += 1) {
      for (let j = 0; j < 2; j += 1) {
        const x = right - j;
        const y = upward ? size - 1 - vert : vert;
        if (isFunction[y][x]) continue;
        if (index < totalBits) {
          modules[y][x] = bit(codewords[index >> 3], 7 - (index & 7));
          index += 1;
        }
        // 掩码 0：(x + y) % 2 === 0 时翻转
        if ((x + y) % 2 === 0) modules[y][x] ^= 1;
      }
    }
  }

  return modules;
}

export function encodeQr(text) {
  const bytes = utf8Bytes(String(text));
  const version = pickVersion(bytes.length);
  if (version < 0) throw new Error('内容太长，超出二维码容量');

  const capacity = DATA_CW_M[version];
  const bits = [];
  const push = (value, count) => {
    for (let i = count - 1; i >= 0; i -= 1) bits.push((value >> i) & 1);
  };

  push(0b0100, 4);                       // 字节模式
  push(bytes.length, version <= 9 ? 8 : 16);
  for (const b of bytes) push(b, 8);

  const capacityBits = capacity * 8;
  if (bits.length > capacityBits) throw new Error('内容太长');
  push(0, Math.min(4, capacityBits - bits.length));   // 终止符
  while (bits.length % 8 !== 0) bits.push(0);         // 补齐到字节

  const dataCw = [];
  for (let i = 0; i < bits.length; i += 8) {
    let byte = 0;
    for (let j = 0; j < 8; j += 1) byte = (byte << 1) | bits[i + j];
    dataCw.push(byte);
  }
  let pad = 0;
  while (dataCw.length < capacity) {
    dataCw.push(pad % 2 === 0 ? 0xec : 0x11);
    pad += 1;
  }

  const blockCount = BLOCKS_M[version];
  const ecLen = EC_CW_M[version];
  const shortLen = Math.floor(capacity / blockCount);
  const numLong = capacity % blockCount;
  const divisor = rsDivisor(ecLen);

  const dataBlocks = [];
  let offset = 0;
  for (let i = 0; i < blockCount; i += 1) {
    const len = shortLen + (i >= blockCount - numLong ? 1 : 0);
    dataBlocks.push(dataCw.slice(offset, offset + len));
    offset += len;
  }
  const ecBlocks = dataBlocks.map((blk) => rsRemainder(blk, divisor));

  const codewords = [];
  const maxLen = Math.max(...dataBlocks.map((blk) => blk.length));
  for (let i = 0; i < maxLen; i += 1) {
    for (const blk of dataBlocks) {
      if (i < blk.length) codewords.push(blk[i]);
    }
  }
  for (let i = 0; i < ecLen; i += 1) {
    for (const blk of ecBlocks) codewords.push(blk[i]);
  }

  return { version, size: version * 4 + 17, modules: buildMatrix(version, codewords) };
}

// 渲染成 SVG path，一个模块一个 1×1 方格，四周留 4 格静区。
export function qrPath(text) {
  const { size, modules } = encodeQr(text);
  const quiet = 4;
  const parts = [];
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      if (modules[y][x] === 1) parts.push(`M${x + quiet} ${y + quiet}h1v1h-1z`);
    }
  }
  return { path: parts.join(''), extent: size + quiet * 2 };
}
