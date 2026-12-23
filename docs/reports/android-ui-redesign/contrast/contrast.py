"""Contrast checker for the Android UI colour tokens (WCAG 2.x relative luminance)."""
import json
import sys


def srgb(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def lum(hex6):
    h = hex6.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b)


def ratio(a, b):
    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def blend(fg_hex, alpha, bg_hex):
    """Composite fg over bg with alpha (for translucent surfaces)."""
    f = fg_hex.lstrip("#"); b = bg_hex.lstrip("#")
    out = []
    for i in range(3):
        fv = int(f[i * 2:i * 2 + 2], 16); bv = int(b[i * 2:i * 2 + 2], 16)
        out.append(round(fv * alpha + bv * (1 - alpha)))
    return "#%02X%02X%02X" % tuple(out)


PAIRS = json.load(open(sys.argv[1], encoding="utf-8"))
fail = 0
rows = []
for name, fg, bg, need in PAIRS:
    r = ratio(fg, bg)
    ok = r >= need
    if not ok:
        fail += 1
    rows.append((name, fg, bg, round(r, 2), need, "PASS" if ok else "FAIL"))
for row in rows:
    print("%-46s %-8s on %-8s  %5.2f  (>=%.1f)  %s" % row)
print("failures:", fail)
sys.exit(1 if fail else 0)