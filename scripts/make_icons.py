"""Generate the PWA icon PNGs with nothing but the standard library.

No Pillow, no npm, no design tool. Shapes are drawn as rectangles and rounded
rectangles at 4x and box-downsampled, which gives clean anti-aliased edges.

Two variants, because `any` and `maskable` want genuinely different artwork:
  - badge:    glyph large on a rounded square, transparent corners
  - maskable: glyph at ~58% on a full-bleed square, so it survives Android
              cropping it to a circle of 80% diameter
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "web" / "icons"

BG = (15, 20, 25)        # --bg-deep
ACCENT = (74, 222, 128)  # --accent
ACCENT_DIM = (34, 160, 94)
SS = 4                   # supersample factor


class Canvas:
    def __init__(self, size: int) -> None:
        self.size = size
        # RGBA, transparent.
        self.px = bytearray(size * size * 4)

    def _blend(self, x: int, y: int, rgb: tuple[int, int, int], alpha: int) -> None:
        if not (0 <= x < self.size and 0 <= y < self.size):
            return
        i = (y * self.size + x) * 4
        self.px[i : i + 4] = bytes((*rgb, alpha))

    def rect(self, x0: float, y0: float, x1: float, y1: float, rgb, alpha: int = 255) -> None:
        for y in range(int(y0), int(y1)):
            for x in range(int(x0), int(x1)):
                self._blend(x, y, rgb, alpha)

    def round_rect(self, x0, y0, x1, y1, radius, rgb, alpha: int = 255) -> None:
        for y in range(int(y0), int(y1)):
            for x in range(int(x0), int(x1)):
                dx = min(x - x0, x1 - 1 - x)
                dy = min(y - y0, y1 - 1 - y)
                if dx < radius and dy < radius:
                    ox, oy = radius - dx, radius - dy
                    if ox * ox + oy * oy > radius * radius:
                        continue
                self._blend(x, y, rgb, alpha)

    def downsample(self, factor: int) -> "Canvas":
        out = Canvas(self.size // factor)
        n = factor * factor
        for y in range(out.size):
            for x in range(out.size):
                r = g = b = a = 0
                for sy in range(factor):
                    for sx in range(factor):
                        i = ((y * factor + sy) * self.size + (x * factor + sx)) * 4
                        pr, pg, pb, pa = self.px[i : i + 4]
                        r += pr * pa
                        g += pg * pa
                        b += pb * pa
                        a += pa
                j = (y * out.size + x) * 4
                if a == 0:
                    out.px[j : j + 4] = b"\x00\x00\x00\x00"
                else:
                    out.px[j : j + 4] = bytes((r // a, g // a, b // a, a // n))
        return out

    def to_png(self, path: Path) -> None:
        raw = bytearray()
        stride = self.size * 4
        for y in range(self.size):
            raw.append(0)  # filter type 0
            raw.extend(self.px[y * stride : (y + 1) * stride])

        def chunk(tag: bytes, data: bytes) -> bytes:
            body = tag + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

        png = b"\x89PNG\r\n\x1a\n"
        png += chunk(b"IHDR", struct.pack(">IIBBBBB", self.size, self.size, 8, 6, 0, 0, 0))
        png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        png += chunk(b"IEND", b"")
        path.write_bytes(png)


def draw_glyph(c: Canvas, cx: float, cy: float, span: float) -> None:
    """Three ascending bars plus a baseline: a budget, read at 32px."""
    bar_w = span * 0.20
    gap = span * 0.10
    left = cx - span / 2
    base = cy + span / 2
    heights = (0.44, 0.70, 1.0)
    colors = (ACCENT_DIM, ACCENT_DIM, ACCENT)
    radius = max(bar_w * 0.22, 1)
    for i, (h, color) in enumerate(zip(heights, colors)):
        x0 = left + i * (bar_w + gap)
        c.round_rect(x0, base - span * h, x0 + bar_w, base, radius, color)
    # Baseline rule, slightly wider than the bars.
    c.rect(left - span * 0.06, base, left + span * 0.06 + 3 * bar_w + 2 * gap, base + span * 0.11, ACCENT)


def build(size: int, *, maskable: bool) -> Canvas:
    big = Canvas(size * SS)
    edge = size * SS
    if maskable:
        # Background must bleed to all four edges; Android crops to a circle.
        big.rect(0, 0, edge, edge, BG)
        draw_glyph(big, edge / 2, edge / 2, edge * 0.42)
    else:
        big.round_rect(0, 0, edge, edge, edge * 0.1875, BG)
        draw_glyph(big, edge / 2, edge / 2, edge * 0.60)
    return big.downsample(SS)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    targets = [
        ("icon-192.png", 192, False),
        ("icon-512.png", 512, False),
        ("icon-maskable-192.png", 192, True),
        ("icon-maskable-512.png", 512, True),
        ("apple-touch-icon-180.png", 180, False),
        ("favicon-32.png", 32, False),
    ]
    for name, size, maskable in targets:
        path = OUT / name
        build(size, maskable=maskable).to_png(path)
        print(f"  {name:<28} {size}x{size}  {path.stat().st_size:>7,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
