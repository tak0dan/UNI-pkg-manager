#!/usr/bin/env python3
"""The UNI logo, computed. Writes assets/uni-logo.svg; every number comes from the design-math formulas.

    DESIGN_MATH=/path/to/design-math python3 tools/logo.py
    rsvg-convert -w 512 -h 512 assets/uni-logo.svg -o assets/uni-logo.png

The mark: a U (one engine) holding one package. Its own artwork, GPL-3.0-or-later like the code.
"""
import os
import sys

sys.path.insert(0, os.environ.get("DESIGN_MATH") or sys.exit("set DESIGN_MATH"))
import designmath as d  # noqa: E402
import tokens  # noqa: E402

t = tokens.make("#ff9d2f", base=16)                       # design-math's own seed and base
s = tokens.scale(16, t["inputs"]["rho"], t["inputs"]["grid"], -3, 6)
size, pad, stroke = s[6], s[1], s[1]                      # 128, 24, 24
width = size - 2 * pad                                    # the U is square: 80
gap = width - 2 * stroke                                  # 32 = s(2)
outer = width // 2                                        # the bowl is a half circle
inner = int(d.inner_radius(outer, stroke))                # nested corners: outer - padding
box = gap - 2 * s[-2]                                     # the package, concentric with the bowl, s(-2) of air each side
left, right, bottom = pad, size - pad, size - pad
turn = bottom - outer

tile = t["color"]["light"]["accent"]
ink = t["color"]["dark"]["surface"]
assert d.contrast(ink, tile) >= tokens.CONTRAST["text_muted"]

u = (f"M{left} {pad}H{left + stroke}V{turn}A{inner} {inner} 0 0 0 {right - stroke} {turn}V{pad}H{right}"
     f"V{turn}A{outer} {outer} 0 0 1 {left} {turn}Z")
svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" role="img" aria-label="UNI">
  <title>UNI</title>
  <rect width="{size}" height="{size}" rx="{s[2]}" fill="{tile}"/>
  <path d="{u}" fill="{ink}"/>
  <rect x="{(size - box) // 2}" y="{turn - box // 2}" width="{box}" height="{box}" rx="{s[-3]}" fill="{ink}"/>
</svg>
"""
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "uni-logo.svg")
with open(out, "w", encoding="utf-8") as fh:
    fh.write(svg)
print(f"{out}\ntile {tile} ink {ink} contrast {d.contrast(ink, tile):.2f}:1; on white {d.contrast(tile, '#ffffff'):.2f}:1, "
      f"on #0d1117 {d.contrast(tile, '#0d1117'):.2f}:1")
