#!/usr/bin/env python3
"""Draw assets/icon.png (512x512 RGBA shelf glyph) with the Python standard library only.

What it does: paints a rounded dark tile with a shelf board and four skill "cards" standing on it; three are
green (clean), one is amber with a white warning bar (a finding). The pixel buffer is written as a PNG through
zlib (IHDR + IDAT + IEND chunks).
Why stdlib: the repo has no dependencies, and the icon must be reproducible by anyone with Python 3.9+.
Usage: python tools/make_icon.py [out.png]   (default: assets/icon.png next to this repo)
Does NOT: anti-alias, read fonts, or need Pillow.
"""
import os
import struct
import sys
import zlib

W = H = 512
BG = (0, 0, 0, 0)
TILE = (24, 32, 48, 255)
BOARD = (203, 213, 225, 255)
CLEAN = (34, 197, 94, 255)
FLAGGED = (245, 158, 11, 255)
BAR = (255, 255, 255, 255)
# (left edge, top edge) of each card; all cards are 72 wide and stand on the board at y = 376.
CARDS = [(84, 168), (176, 128), (268, 200), (360, 148)]
FLAGGED_INDEX = 2


def inside_round_rect(x, y, x0, y0, x1, y1, r):
    """True if pixel (x, y) is inside the rectangle [x0, x1) x [y0, y1) with corner radius r."""
    if not (x0 <= x < x1 and y0 <= y < y1):
        return False
    cx = min(max(x, x0 + r), x1 - 1 - r)
    cy = min(max(y, y0 + r), y1 - 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def pixel(x, y):
    """Colour of one pixel of the glyph (layers from top to bottom)."""
    if not inside_round_rect(x, y, 32, 32, 480, 480, 72):
        return BG
    if inside_round_rect(x, y, 64, 376, 448, 408, 12):  # the shelf board
        return BOARD
    for index, (x0, y0) in enumerate(CARDS):
        if inside_round_rect(x, y, x0, y0, x0 + 72, 376, 14):
            if index != FLAGGED_INDEX:
                return CLEAN
            # warning mark on the flagged card: a vertical bar and a dot under it
            if inside_round_rect(x, y, x0 + 28, y0 + 28, x0 + 44, y0 + 108, 8):
                return BAR
            if inside_round_rect(x, y, x0 + 28, y0 + 124, x0 + 44, y0 + 140, 8):
                return BAR
            return FLAGGED
    return TILE


def png(width, height, rows):
    """Encode RGBA rows (lists of 4-tuples) as PNG bytes."""
    raw = b"".join(b"\x00" + bytes(c for px in r for c in px) for r in rows)  # filter type 0 per row

    def chunk(kind, data):
        """One PNG chunk: length, type, data, CRC of type + data."""
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main():
    """Write the icon to argv[1] or to assets/icon.png in this repository and print the path."""
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon.png")
    with open(out, "wb") as f:
        f.write(png(W, H, [[pixel(x, y) for x in range(W)] for y in range(H)]))
    print(out)


if __name__ == "__main__":
    main()
