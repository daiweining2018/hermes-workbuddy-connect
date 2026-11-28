"""A QR encoder, because a login link nobody can scan is a login link nobody uses.

The plugin ships with no third-party dependencies — that is the whole point of
it — so this is the QR spec implemented directly: byte mode, error correction
level M, versions 1 to 10 (up to ~200 bytes, far more than a verification URL).
The same matrix can be drawn as a PNG for the desktop card or as text for a
terminal.

Nothing here is clever. Tables are the published ones, Reed-Solomon runs in
GF(256) with the standard generator polynomial, and the mask is chosen by the
four penalty rules. If a symbol ever fails to scan, the bug is in this file and
not in the caller.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# GF(256) — the field QR's Reed-Solomon works in
# ---------------------------------------------------------------------------

_EXP = [0] * 512
_LOG = [0] * 256
_value = 1
for _i in range(255):
    _EXP[_i] = _value
    _LOG[_value] = _i
    _value <<= 1
    if _value & 0x100:
        _value ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    """Generator polynomial for `degree` EC codewords: prod (x - a^i)."""
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _mul(coef, _EXP[i])
        poly = nxt
    return poly


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    """Remainder of data * x^degree divided by the generator."""
    gen = _rs_generator(degree)
    out = [0] * degree
    for byte in data:
        factor = byte ^ out[0]
        out = out[1:] + [0]
        if factor:
            for i, coef in enumerate(gen[1:]):
                out[i] ^= _mul(coef, factor)
    return out


# ---------------------------------------------------------------------------
# Version tables for error-correction level M
# (total codewords, ec codewords per block, [(blocks, data codewords per block)])
# ---------------------------------------------------------------------------

_VERSIONS_M: dict[int, tuple[int, int, list[tuple[int, int]]]] = {
    1: (26, 10, [(1, 16)]),
    2: (44, 16, [(1, 28)]),
    3: (70, 26, [(1, 44)]),
    4: (100, 18, [(2, 32)]),
    5: (134, 24, [(2, 43)]),
    6: (172, 16, [(4, 27)]),
    7: (196, 18, [(4, 31)]),
    8: (242, 22, [(2, 38), (2, 39)]),
    9: (292, 22, [(3, 36), (2, 37)]),
    10: (346, 26, [(4, 43), (1, 44)]),
}

_ALIGNMENT = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

_EC_BITS = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}


def _data_codewords(version: int) -> int:
    total, ec, groups = _VERSIONS_M[version]
    return total - ec * sum(count for count, _ in groups)


def _fits(length: int, version: int) -> bool:
    """Byte-mode capacity: 4 mode bits + count bits + 8 bits per byte."""
    count_bits = 8 if version < 10 else 16
    return length * 8 + 4 + count_bits <= _data_codewords(version) * 8


def _pick_version(length: int) -> int:
    for version in sorted(_VERSIONS_M):
        if _fits(length, version):
            return version
    raise ValueError(f"payload too long for this encoder: {length} bytes")


# ---------------------------------------------------------------------------
# Bit stream -> codewords
# ---------------------------------------------------------------------------


def _encode_data(payload: bytes, version: int) -> list[int]:
    count_bits = 8 if version < 10 else 16
    bits: list[int] = []

    def push(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    push(0b0100, 4)                     # byte mode
    push(len(payload), count_bits)
    for byte in payload:
        push(byte, 8)

    capacity = _data_codewords(version) * 8
    bits.extend([0] * min(4, capacity - len(bits)))     # terminator
    while len(bits) % 8:
        bits.append(0)

    codewords = [int("".join(str(b) for b in bits[i:i + 8]), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    index = 0
    while len(codewords) < _data_codewords(version):
        codewords.append(pad[index % 2])
        index += 1
    return codewords


def _interleave(codewords: list[int], version: int) -> list[int]:
    _, ec_len, groups = _VERSIONS_M[version]
    blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, size in groups:
        for _ in range(count):
            block = codewords[offset:offset + size]
            offset += size
            blocks.append(block)
            ec_blocks.append(_rs_remainder(block, ec_len))

    out: list[int] = []
    longest = max(len(block) for block in blocks)
    for i in range(longest):
        for block in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ec_len):
        for block in ec_blocks:
            out.append(block[i])
    return out


# ---------------------------------------------------------------------------
# Matrix
# ---------------------------------------------------------------------------


class Matrix:
    """A QR symbol: `size` x `size` modules, True = dark."""

    def __init__(self, version: int) -> None:
        self.version = version
        self.size = 17 + 4 * version
        self.modules = [[False] * self.size for _ in range(self.size)]
        self.reserved = [[False] * self.size for _ in range(self.size)]

    def set(self, row: int, col: int, dark: bool, *, reserve: bool = True) -> None:
        if 0 <= row < self.size and 0 <= col < self.size:
            self.modules[row][col] = dark
            if reserve:
                self.reserved[row][col] = True

    def rows(self) -> list[list[bool]]:
        return self.modules


def _draw_finder(matrix: Matrix, row: int, col: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = row + dr, col + dc
            if not (0 <= r < matrix.size and 0 <= c < matrix.size):
                continue
            inside = 0 <= dr <= 6 and 0 <= dc <= 6
            ring = inside and (dr in (0, 6) or dc in (0, 6))
            core = inside and 2 <= dr <= 4 and 2 <= dc <= 4
            matrix.set(r, c, ring or core)


def _draw_timing(matrix: Matrix) -> None:
    for i in range(8, matrix.size - 8):
        dark = i % 2 == 0
        matrix.set(6, i, dark)
        matrix.set(i, 6, dark)


def _draw_alignment(matrix: Matrix) -> None:
    centers = _ALIGNMENT[matrix.version]
    for row in centers:
        for col in centers:
            # Skip the three corners occupied by finder patterns.
            if (row == 6 and col == 6) or (row == 6 and col == matrix.size - 7) or (
                row == matrix.size - 7 and col == 6
            ):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    edge = max(abs(dr), abs(dc))
                    matrix.set(row + dr, col + dc, edge != 1)


def _draw_format(matrix: Matrix, mask: int) -> None:
    data = (_EC_BITS["M"] << 3) | mask
    # BCH(15,5): divide data * x^10 by 0x537 and keep the remainder.
    value = data << 10
    for i in range(4, -1, -1):
        if value & (1 << (i + 10)):
            value ^= 0x537 << i
    bits = ((data << 10) | value) ^ 0x5412

    positions_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    # Most significant bit first: bit 14 sits at (8,0) and the word walks right
    # along row 8, then up column 8. Getting this backwards still produces a
    # picture that looks like a QR code and cannot be scanned, which is exactly
    # how it went wrong the first time.
    for index, (row, col) in enumerate(positions_a):
        matrix.set(row, col, bool((bits >> (14 - index)) & 1))

    positions_b = [(matrix.size - 1 - i, 8) for i in range(7)]
    positions_b += [(8, matrix.size - 8 + i) for i in range(8)]
    for index, (row, col) in enumerate(positions_b):
        matrix.set(row, col, bool((bits >> (14 - index)) & 1))

    matrix.set(matrix.size - 8, 8, True)     # dark module


def _draw_version(matrix: Matrix) -> None:
    if matrix.version < 7:
        return
    value = matrix.version << 12
    for i in range(6, -1, -1):
        if value & (1 << (i + 12)):
            value ^= 0x1F25 << i
    bits = (matrix.version << 12) | value
    for i in range(18):
        dark = (bits >> i) & 1 == 1
        row, col = i // 3, i % 3
        matrix.set(row, matrix.size - 11 + col, bool(dark))
        matrix.set(matrix.size - 11 + col, row, bool(dark))


def _place_data(matrix: Matrix, codewords: list[int]) -> None:
    bits: list[int] = []
    for word in codewords:
        for shift in range(7, -1, -1):
            bits.append((word >> shift) & 1)

    index = 0
    col = matrix.size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(matrix.size - 1, -1, -1) if upward else range(matrix.size)
        for row in rows:
            for offset in (0, 1):
                c = col - offset
                if matrix.reserved[row][c]:
                    continue
                dark = bits[index] == 1 if index < len(bits) else False
                matrix.modules[row][c] = dark
                index += 1
        upward = not upward
        col -= 2


_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)


def _apply_mask(matrix: Matrix, mask: int) -> Matrix:
    out = Matrix(matrix.version)
    out.modules = [row[:] for row in matrix.modules]
    out.reserved = [row[:] for row in matrix.reserved]
    rule = _MASKS[mask]
    for row in range(out.size):
        for col in range(out.size):
            if not out.reserved[row][col] and rule(row, col):
                out.modules[row][col] = not out.modules[row][col]
    return out


def _penalty(matrix: Matrix) -> int:
    size = matrix.size
    modules = matrix.modules
    score = 0

    # Rule 1: runs of five or more same-coloured modules.
    for line in list(modules) + [list(col) for col in zip(*modules)]:
        run = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    # Rule 2: 2x2 blocks of one colour.
    for row in range(size - 1):
        for col in range(size - 1):
            block = {modules[row][col], modules[row][col + 1],
                     modules[row + 1][col], modules[row + 1][col + 1]}
            if len(block) == 1:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns.
    pattern_a = [True, False, True, True, True, False, True, False, False, False, False]
    pattern_b = pattern_a[::-1]
    for line in list(modules) + [list(col) for col in zip(*modules)]:
        for i in range(size - 10):
            window = line[i:i + 11]
            if window == pattern_a or window == pattern_b:
                score += 40

    # Rule 4: deviation from a 50% dark ratio.
    dark = sum(sum(1 for cell in row if cell) for row in modules)
    ratio = dark * 100 // (size * size)
    score += abs(ratio - 50) // 5 * 10
    return score


def encode(text: str, *, ec: str = "M") -> Matrix:
    """Encode `text` as a QR symbol (byte mode, level M)."""
    if ec != "M":
        raise ValueError("only error-correction level M is implemented")
    payload = text.encode("utf-8")
    version = _pick_version(len(payload))
    codewords = _interleave(_encode_data(payload, version), version)

    base = Matrix(version)
    _draw_finder(base, 0, 0)
    _draw_finder(base, 0, base.size - 7)
    _draw_finder(base, base.size - 7, 0)
    _draw_timing(base)
    _draw_alignment(base)
    _draw_version(base)
    _draw_format(base, 0)          # reserve the area; bits are rewritten per mask
    _place_data(base, codewords)

    best: Matrix | None = None
    best_score = None
    for mask in range(8):
        candidate = _apply_mask(base, mask)
        _draw_format(candidate, mask)
        score = _penalty(candidate)
        if best_score is None or score < best_score:
            best, best_score = candidate, score
    assert best is not None
    return best


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def to_png(matrix: Matrix, path: Any, *, scale: int = 8, border: int = 4) -> str:
    """Write a PNG (1-bit greyscale) and return the path."""
    size = matrix.size + border * 2
    pixels = bytearray()
    for row in range(size):
        line = bytearray()
        for col in range(size):
            r, c = row - border, col - border
            dark = 0 <= r < matrix.size and 0 <= c < matrix.size and matrix.modules[r][c]
            value = 0 if dark else 255
            line.extend(bytes([value]) * scale)
        for _ in range(scale):
            pixels.extend(b"\x00" + bytes(line))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    width = size * scale
    header = struct.pack(">IIBBBBB", width, width, 8, 0, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(bytes(pixels), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)
    return str(path)


def to_text(matrix: Matrix, *, quiet: int = 2) -> str:
    """Two-character blocks, for a terminal. Scannable on a dark background."""
    rows = []
    blank = "  " * (matrix.size + quiet * 2)
    for _ in range(quiet):
        rows.append(blank)
    for row in matrix.modules:
        line = "  " * quiet
        for dark in row:
            line += "██" if dark else "  "
        line += "  " * quiet
        rows.append(line)
    for _ in range(quiet):
        rows.append(blank)
    return "\n".join(rows)


def login_qr(url: str, code: str = "", *, out: Any = None) -> dict[str, Any]:
    """Render a login link as a scannable code. Returns paths, never raises.

    A QR is a convenience: if anything goes wrong the caller still has the URL
    and the code, so this reports the failure instead of taking the login down
    with it.
    """
    result: dict[str, Any] = {"ok": False, "url": url, "code": code}
    if not url:
        result["error"] = "没有可编码的链接"
        return result
    try:
        matrix = encode(url)
    except ValueError as exc:
        result["error"] = str(exc)
        return result

    target = Path(out) if out else Path.home() / ".workbuddy2api" / "login-qr.png"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        to_png(matrix, target, scale=8, border=4)
    except OSError as exc:
        result["error"] = f"写图失败：{exc}"
        return result

    result.update({
        "ok": True,
        "png": str(target),
        "version": matrix.version,
        "text": to_text(matrix),
    })
    return result
