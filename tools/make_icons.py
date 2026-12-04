# -*- coding: utf-8 -*-
"""生成 PWA 图标（纯标准库，无 Pillow 依赖）。"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

BG = (28, 26, 23)
FG = (247, 244, 238)
ACCENT = (156, 43, 31)


def _rounded(x: float, y: float, w: int, h: int, r: float) -> bool:
    if x < 0 or y < 0 or x >= w or y >= h:
        return False
    cx = min(max(x, r), w - r)
    cy = min(max(y, r), h - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def render(size: int) -> bytes:
    ss = 3
    W = size * ss
    canvas = [[BG for _ in range(W)] for _ in range(W)]

    bar_w = int(W * 0.086)
    gap = int(W * 0.051)
    heights = [0.24, 0.41, 0.58, 0.41, 0.24]
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    start = (W - total) // 2
    radius = W * 0.018

    for idx, ratio in enumerate(heights):
        bh = int(W * ratio)
        bx = start + idx * (bar_w + gap)
        by = (W - bh) // 2
        color = ACCENT if idx == 2 else FG
        for y in range(by, by + bh):
            for x in range(bx, bx + bar_w):
                if _rounded(x - bx, y - by, bar_w, bh, radius):
                    canvas[y][x] = color

    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            r = g = b = 0
            for dy in range(ss):
                for dx in range(ss):
                    px = canvas[y * ss + dy][x * ss + dx]
                    r += px[0]
                    g += px[1]
                    b += px[2]
            n = ss * ss
            rows.extend((r // n, g // n, b // n))
    return bytes(rows)


def write_png(path: Path, size: int) -> None:
    raw = render(size)
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    print(f"  icon -> {path.name} ({size}x{size}, {len(png) / 1024:.1f} KB)")


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "web" / "icons"
    write_png(out / "icon-192.png", 192)
    write_png(out / "icon-512.png", 512)
