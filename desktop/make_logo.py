"""Build the AWS Software Factory logo: an "F" monogram made of three forward-leaning bars
that step down in length - orange on top, white beneath - on a navy app tile.

Writes into the given folder (default: desktop/ui):
  logo.svg  the full app icon: monogram on the rounded navy tile
  mark.svg  the monogram alone, for the navy sidebar
and renders logo.svg to the 1024px desktop/icon.png that make_app.sh turns into the .icns.

No dependencies; the PNG render uses macOS's `sips`.
To rebuild: python desktop/make_logo.py && desktop/make_app.sh"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "ui"

NAVY_HI, NAVY_LO = "#2b394b", "#1c2633"
ORANGE, WHITE = "#ff9900", "#ffffff"

# Everything is drawn on a 100-unit square, centred on (50, 50).
LEAN = 0.28                    # horizontal shift per unit of height: the forward slant
THICK, GAP = 12.0, 5.75        # bar height and the space between bars
LEFT = 28.5                    # the bars' shared left edge, before the slant
BARS = [(71.5, ORANGE), (59.5, WHITE), (42.5, WHITE)]   # right edge and colour, top to bottom
SOFT = 2.2                     # outline stroke that rounds the corners

TOP = 50 - (len(BARS) * THICK + (len(BARS) - 1) * GAP) / 2


def lean(x, y):
    return x - LEAN * (y - 50), y


def monogram():
    out = []
    for k, (right, colour) in enumerate(BARS):
        y0 = TOP + k * (THICK + GAP)
        pts = [lean(LEFT, y0), lean(right, y0), lean(right, y0 + THICK), lean(LEFT, y0 + THICK)]
        d = "M" + " L".join(f"{x:.2f} {y:.2f}" for x, y in pts) + "Z"
        out.append(f'<path d="{d}" fill="{colour}" stroke="{colour}" stroke-width="{SOFT}" stroke-linejoin="round"/>')
    return "\n  ".join(out)


# App icon: the macOS icon grid - an 824px tile centred in 1024px - scaled to 100 units.
TILE, RADIUS = 80.5, 18.1
logo = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
  <defs><linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="{NAVY_HI}"/><stop offset="1" stop-color="{NAVY_LO}"/>
  </linearGradient></defs>
  <rect x="{50 - TILE / 2}" y="{50 - TILE / 2}" width="{TILE}" height="{TILE}" rx="{RADIUS}" fill="url(#tile)"/>
  {monogram()}
</svg>
"""

# Sidebar mark: the monogram alone, cropped to its own bounds so it fills the 32px slot.
bottom = 100 - TOP
x_min, x_max = lean(LEFT, bottom)[0], lean(BARS[0][0], TOP)[0]
side = max(x_max - x_min, bottom - TOP) + SOFT + 1
mark = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="{(x_min + x_max) / 2 - side / 2:.2f} {50 - side / 2:.2f} {side:.2f} {side:.2f}">
  {monogram()}
</svg>
"""

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "logo.svg").write_text(logo)
(OUT / "mark.svg").write_text(mark)

icon = HERE / "icon.png"
subprocess.run(["sips", "-s", "format", "png", "-z", "1024", "1024", str(OUT / "logo.svg"), "--out", str(icon)],
               check=True, stdout=subprocess.DEVNULL)
print(f"wrote {OUT / 'logo.svg'}, {OUT / 'mark.svg'}, {icon}")
