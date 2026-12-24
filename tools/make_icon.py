#!/usr/bin/env python3
"""Draw the bo3mac app icons (original artwork: a squircle with three bars) as an .icns file.

Usage: make_icon.py OUT.icns [--builder]
BO3 Mac is amber on obsidian; BO3 Mac Builder is the same mark, obsidian on amber.
"""
import math
import os
import struct
import subprocess
import sys
import tempfile
import zlib


def write_png(path, w, h, rgba_bytes):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = bytearray()
    row_len = w * 4
    for y in range(h):
        raw.append(0)
        raw.extend(rgba_bytes[y * row_len : (y + 1) * row_len])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def render_icon(size, builder):
    buf = bytearray(size * size * 4)
    half = size * 0.5
    rad = size * 0.44
    # Superellipse (macOS squircle) + glowing amber III bars
    for y in range(size):
        ny = (y + 0.5 - half) / rad
        ay = abs(ny)
        for x in range(size):
            nx = (x + 0.5 - half) / rad
            ax = abs(nx)
            sq = (ax ** 4.6) + (ay ** 4.6)
            if sq > 1.08:
                continue
            alpha = 1.0 if sq <= 0.94 else max(0.0, (1.08 - sq) / 0.14)
            if builder:
                # Amber vertical gradient background
                t = (ny + 1.0) * 0.5
                bg_r, bg_g, bg_b = 255, int(170 - 70 * t), int(40 - 30 * t)
            else:
                # Obsidian radial gradient background
                dist = math.hypot(nx, ny)
                bg_r = int(20 + 24 * max(0.0, 1.0 - dist * 0.85))
                bg_g = int(19 + 18 * max(0.0, 1.0 - dist * 0.85))
                bg_b = int(22 + 16 * max(0.0, 1.0 - dist * 0.85))
            # Subtle inner rim
            if 0.84 < sq <= 0.96:
                bg_r = min(255, bg_r + 22)
                bg_g = min(255, bg_g + 16)
                bg_b = min(255, bg_b + 10)
            r, g, b = bg_r, bg_g, bg_b
            # Three crisp glowing bars ("III")
            if -0.52 <= ny <= 0.52:
                bar_glow = 0.0
                for cx in (-0.34, 0.0, 0.34):
                    dx = abs(nx - cx)
                    if dx <= 0.085:
                        bar_glow = 1.0
                    elif dx <= 0.18:
                        bar_glow = max(bar_glow, (0.18 - dx) / 0.095 * 0.28)
                if bar_glow > 0.0:
                    t = (ny + 0.52) / 1.04
                    fr, fg, fb = (24, 22, 26) if builder else (255, int(165 - 55 * t), int(30 - 15 * t))
                    r = int(r * (1.0 - bar_glow) + fr * bar_glow)
                    g = int(g * (1.0 - bar_glow) + fg * bar_glow)
                    b = int(b * (1.0 - bar_glow) + fb * bar_glow)
            idx = (y * size + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = int(alpha * 255)
    return buf


def main():
    out, builder = sys.argv[1], "--builder" in sys.argv[2:]
    with tempfile.TemporaryDirectory() as tmp:
        iconset = os.path.join(tmp, "AppIcon.iconset")
        os.mkdir(iconset)
        for sz in (16, 32, 64, 128, 256, 512):
            px = render_icon(sz, builder)
            write_png(os.path.join(iconset, f"icon_{sz}x{sz}.png"), sz, sz, px)
            if sz >= 32:
                half = sz // 2
                write_png(os.path.join(iconset, f"icon_{half}x{half}@2x.png"), sz, sz, px)
        subprocess.check_call(["iconutil", "-c", "icns", iconset, "-o", out])


if __name__ == "__main__":
    main()
