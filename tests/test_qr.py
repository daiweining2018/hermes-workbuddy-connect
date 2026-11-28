"""Tests for qr.py — the encoder has to be right, not just plausible.

A QR code that renders but does not scan is worse than no QR code: the user
points a phone at it, nothing happens, and they conclude the login is broken.
So these tests check the parts a picture cannot show — that the format bits
decode back to the mask we chose, and that the codewords read out of the final
matrix (unmasked, in the spec's zigzag order, de-interleaved) have zero
Reed-Solomon syndromes, i.e. that what we drew is what we meant to encode.

They do NOT replace scanning a symbol with a real camera. They catch the bugs
that would make that scan fail.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import qr  # noqa: E402


URL = "https://example.com/verify?code=ABCD-1234"


def _format_positions_a(size: int) -> list[tuple[int, int]]:
    return [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]


# The published format strings for level M, mask 0..7 (ISO/IEC 18004 table C.1).
# Hardcoded on purpose: these are the external anchor for the bit order, which is
# the one detail that is easy to get backwards and impossible to see by eye.
FORMAT_M = {
    0: "101010000010010",
    1: "101000100100101",
    2: "101111001111100",
    3: "101101101001011",
    4: "100010111111001",
    5: "100000011001110",
    6: "100111110010111",
    7: "100101010100000",
}


def _read_format(matrix) -> tuple[int, int]:
    """Read the 15 format bits back and split them into (ec_bits, mask)."""
    bits = 0
    for index, (row, col) in enumerate(_format_positions_a(matrix.size)):
        if matrix.modules[row][col]:
            bits |= 1 << (14 - index)
    bits ^= 0x5412
    data = bits >> 10
    return (data >> 3) & 0b11, data & 0b111


def _format_string(matrix) -> str:
    """The 15 format modules as drawn, most significant bit first."""
    out = ""
    for row, col in _format_positions_a(matrix.size):
        out += "1" if matrix.modules[row][col] else "0"
    return out


def _bch_ok(bits: int) -> bool:
    """The 15-bit format word must be divisible by the generator 0x537."""
    value = bits
    for i in range(4, -1, -1):
        if value & (1 << (i + 10)):
            value ^= 0x537 << i
    return value == 0


def _extract_codewords(matrix) -> list[int]:
    """Unmask, walk the zigzag, and return the codewords in the drawn order."""
    size = matrix.size
    mask_rule = qr._MASKS[_chosen_mask(matrix)]
    flat: list[int] = []
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for offset in (0, 1):
                c = col - offset
                if matrix.reserved[row][c]:
                    continue
                dark = matrix.modules[row][c]
                if mask_rule(row, c):
                    dark = not dark
                flat.append(1 if dark else 0)
        upward = not upward
        col -= 2
    return [
        int("".join(str(b) for b in flat[i:i + 8]), 2)
        for i in range(0, len(flat) - 7, 8)
    ]


def _chosen_mask(matrix) -> int:
    return _read_format(matrix)[1]


def _deinterleave(codewords: list[int], version: int) -> list[list[int]]:
    _, ec_len, groups = qr._VERSIONS_M[version]
    sizes = []
    for count, size in groups:
        sizes.extend([size] * count)
    blocks: list[list[int]] = [[] for _ in sizes]
    index = 0
    for i in range(max(sizes)):
        for b, size in enumerate(sizes):
            if i < size:
                blocks[b].append(codewords[index])
                index += 1
    ec_blocks: list[list[int]] = [[] for _ in sizes]
    for i in range(ec_len):
        for b in range(len(sizes)):
            ec_blocks[b].append(codewords[index])
            index += 1
    return [block + ec for block, ec in zip(blocks, ec_blocks)]


def _syndromes_zero(block: list[int], ec_len: int) -> bool:
    """A valid RS codeword evaluates to zero at a^0 .. a^(ec_len-1)."""
    for i in range(ec_len):
        alpha = qr._EXP[i]
        acc = 0
        for coef in block:
            acc = qr._mul(acc, alpha) ^ coef
        if acc != 0:
            return False
    return True


def test_version_and_size() -> None:
    matrix = qr.encode(URL)
    assert matrix.version == 3, matrix.version
    assert matrix.size == 17 + 4 * 3
    assert matrix.version == qr._pick_version(len(URL.encode()))


def test_format_strings_match_the_published_table() -> None:
    """Each mask must produce the spec's format string, bit for bit."""
    for mask, expected in FORMAT_M.items():
        base = qr.Matrix(qr._pick_version(len(URL.encode())))
        qr._draw_finder(base, 0, 0)
        qr._draw_finder(base, 0, base.size - 7)
        qr._draw_finder(base, base.size - 7, 0)
        qr._draw_timing(base)
        qr._draw_alignment(base)
        qr._draw_version(base)
        qr._draw_format(base, mask)
        assert _format_string(base) == expected, (mask, _format_string(base), expected)


def test_format_bits_are_valid_bch() -> None:
    matrix = qr.encode(URL)
    bits = 0
    for index, (row, col) in enumerate(_format_positions_a(matrix.size)):
        if matrix.modules[row][col]:
            bits |= 1 << (14 - index)
    assert _bch_ok(bits ^ 0x5412), "format info is not a valid BCH(15,5) word"
    ec_bits, mask = _read_format(matrix)
    assert ec_bits == qr._EC_BITS["M"], f"wrong EC level bits: {ec_bits:02b}"
    assert 0 <= mask <= 7


def test_codewords_round_trip_with_zero_syndromes() -> None:
    """The matrix must decode back to valid Reed-Solomon blocks."""
    matrix = qr.encode(URL)
    codewords = _extract_codewords(matrix)
    total, ec_len, _ = qr._VERSIONS_M[matrix.version]
    assert len(codewords) >= total, f"only {len(codewords)} codewords placed"
    blocks = _deinterleave(codewords[:total], matrix.version)
    for index, block in enumerate(blocks):
        assert _syndromes_zero(block, ec_len), f"block {index} has non-zero syndromes"


def test_payload_survives_the_round_trip() -> None:
    """Re-read the data codewords and compare with what we asked to encode."""
    matrix = qr.encode(URL)
    codewords = _extract_codewords(matrix)
    blocks = _deinterleave(codewords[:qr._VERSIONS_M[matrix.version][0]], matrix.version)
    data = [byte for block in blocks for byte in block[: len(block) - qr._VERSIONS_M[matrix.version][1]]]
    assert data == qr._encode_data(URL.encode(), matrix.version), "payload changed in the matrix"


def test_finder_patterns() -> None:
    matrix = qr.encode(URL)
    size = matrix.size
    for row, col in ((0, 0), (0, size - 7), (size - 7, 0)):
        assert matrix.modules[row][col], "finder corner must be dark"
        assert not matrix.modules[row + 1][col + 1], "finder inner ring must be light"
        assert matrix.modules[row + 3][col + 3], "finder core must be dark"


def test_too_long_payload_raises() -> None:
    try:
        qr.encode("x" * 400)
    except ValueError as exc:
        assert "too long" in str(exc)
    else:
        raise AssertionError("oversized payload must raise, not silently truncate")


def test_png_is_a_valid_image() -> None:
    path = Path(__file__).resolve().parent / "_qr_test.png"
    matrix = qr.encode(URL, )
    qr.to_png(matrix, path, scale=4, border=4)
    try:
        raw = path.read_bytes()
        assert raw.startswith(b"\x89PNG\r\n\x1a\n"), "not a PNG"
        width, height = struct.unpack(">II", raw[16:24])
        expected = (matrix.size + 8) * 4
        assert (width, height) == (expected, expected), (width, height, expected)
        # IDAT must decompress to the row count we declared (filter byte per row).
        start = raw.index(b"IDAT") + 4
        length = struct.unpack(">I", raw[start - 8:start - 4])[0]
        data = zlib.decompress(raw[start:start + length])
        assert len(data) == height * (width + 1), len(data)
    finally:
        path.unlink(missing_ok=True)


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(tests)} tests)")


if __name__ == "__main__":
    main()
