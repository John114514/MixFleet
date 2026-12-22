"""Generate the MixFleet application icon (multi-size .ico) using only the Python standard library.

The mark is a rounded blue-violet tile with a white "M" (MixFleet). Rendered by supersampling a
signed-distance field, so the output is deterministic on any machine.

Usage:
    python packaging/make_icon.py [--out packaging/assets/mixfleet.ico]
"""
from __future__ import annotations

import argparse
import math
import struct
import zlib
from pathlib import Path

SIZES = [16, 24, 32, 48, 64, 128, 256]
SS = 4  # supersampling factor per axis


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def rounded_rect_sdf(px: float, py: float, cx: float, cy: float, hw: float, hh: float, radius: float) -> float:
    qx = abs(px - cx) - (hw - radius)
    qy = abs(py - cy) - (hh - radius)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return outside + inside - radius


def segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    t = clamp((wx * vx + wy * vy) / (vx * vx + vy * vy), 0.0, 1.0)
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def sample(u: float, v: float) -> tuple[float, float, float, float]:
    """Color/alpha for normalized coordinates (u, v) in [0, 1]."""
    # Rounded square tile: inset 3% on each side, corner radius 22%.
    tile = rounded_rect_sdf(u, v, 0.5, 0.5, 0.47, 0.47, 0.215)
    tile_alpha = clamp(0.5 - tile * 256.0 * 0.5, 0.0, 1.0)
    # Diagonal gradient #2563EB -> #7C3AED, slightly lighter towards the top-left.
    t = clamp((u * 0.45 + v * 0.55), 0.0, 1.0)
    r = 0x25 + (0x7C - 0x25) * t
    g = 0x63 + (0x3A - 0x63) * t
    b = 0xEB + (0xED - 0xEB) * t
    r, g, b = r / 255.0, g / 255.0, b / 255.0

    # White "M": stroke half-width 0.058, geometry tuned for 16px legibility.
    hw = 0.060
    points = [(0.265, 0.72), (0.265, 0.29), (0.50, 0.565), (0.735, 0.29), (0.735, 0.72)]
    dist = min(segment_distance(u, v, *points[i], *points[i + 1]) for i in range(len(points) - 1))
    m_alpha = clamp((hw - dist) * 256.0 * 0.9 + 0.5, 0.0, 1.0)
    # Small coral dot (the "fleet" spark) at the top-right for a touch of color.
    dot = math.hypot(u - 0.775, v - 0.235)
    dot_alpha = clamp((0.055 - dot) * 256.0 * 0.9 + 0.5, 0.0, 1.0)
    r = r + (1.0 - r) * m_alpha
    g = g + (1.0 - g) * m_alpha
    b = b + (1.0 - b) * m_alpha
    r_dot, g_dot, b_dot = 1.0, 0.72, 0.25
    r = r + (r_dot - r) * dot_alpha
    g = g + (g_dot - g) * dot_alpha
    b = b + (b_dot - b) * dot_alpha
    return r, g, b, tile_alpha


def render_rgba(size: int) -> bytes:
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(SS):
                for sx in range(SS):
                    u = (x + (sx + 0.5) / SS) / size
                    v = (y + (sy + 0.5) / SS) / size
                    r, g, b, a = sample(u, v)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            n = SS * SS
            alpha = acc[3] / n
            if alpha <= 0.0001:
                row += bytes((0, 0, 0, 0))
                continue
            # Un-premultiply for straight-alpha PNG.
            r = clamp(acc[0] / acc[3], 0.0, 1.0)
            g = clamp(acc[1] / acc[3], 0.0, 1.0)
            b = clamp(acc[2] / acc[3], 0.0, 1.0)
            row += bytes((int(round(r * 255)), int(round(g * 255)), int(round(b * 255)), int(round(alpha * 255))))
        rows.append(bytes(row))
    return png_encode(size, size, rows)


def png_encode(width: int, height: int, rows: list[bytes]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + row for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def build_ico(images: dict[int, bytes]) -> bytes:
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)
    entries = b""
    blobs = b""
    offset = 6 + 16 * count
    for size in sorted(images):
        data = images[size]
        entries += struct.pack(
            "<BBBBHHII",
            0 if size >= 256 else size,
            0 if size >= 256 else size,
            0,
            0,
            1,
            32,
            len(data),
            offset,
        )
        blobs += data
        offset += len(data)
    return header + entries + blobs


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate MixFleet .ico")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent / "assets" / "mixfleet.ico"))
    parser.add_argument("--png", default="", help="Also write the 256px PNG to this path")
    args = parser.parse_args()
    images = {size: render_rgba(size) for size in SIZES}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(build_ico(images))
    print(f"icon written: {out} ({out.stat().st_size} bytes, sizes={SIZES})")
    if args.png:
        png_path = Path(args.png)
        png_path.parent.mkdir(parents=True, exist_ok=True)
        png_path.write_bytes(images[256])
        print(f"png written: {png_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
