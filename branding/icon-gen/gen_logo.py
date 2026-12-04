# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""vam-mcp logo (concept V4, chosen 2026-11-27): "VAM / MCP" in the letters of VaM's own mark.

VaM's mark (VaM.exe's icon) is built from slanted bars with flat ends, two tones per letter: a
black V and a blue A drawn as a bare peak on top, a magenta M below. Here VAM sits on one row and
MCP below it, each with its own M (V1, which shared one M as "VA / MCP", is the runner-up in
branding/concepts/). The C is a chevron the way VaM's A is, and the P is a slanted stem with a
chevron bowl. VaM's slant (0.525 across per unit down) is too wide to fit MCP
in a square, so this uses 0.40. Colours are sampled from VaM.exe's icon. On a white tile, as
VaM's mark is drawn for light backgrounds. Exploration and checks: branding/concepts/.

Writes the SVG master and 128/256/512/1024 PNGs from the same geometry (128-unit grid); the 512 is
the Hub resource icon. Needs Pillow.
    python branding/icon-gen/gen_logo.py
"""

import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(HERE)

TILE = "#FFFFFF"
BLACK, GREY = "#000000", "#333233"  # V and P
BLUE, VIOLET = "#397BF4", "#3F3DE1"  # A and C
MAGENTA, PURPLE = "#EF38EF", "#9C36A5"  # M

SLANT = 0.40  # horizontal run per unit of letter height
THICK = 0.30  # bar width, horizontal, per unit of letter height
GAP = 0.10  # between letters
ROW_GAP = 0.28  # between the rows
BOX = (14, 114)  # the square the mark is fitted into, on the 128 grid


def _bar(top_x, bot_x, y0, y1, col):
    """A slanted bar with flat (horizontal) ends: centre top_x at y0, centre bot_x at y1."""
    h = THICK / 2
    return ("poly", [(top_x - h, y0), (top_x + h, y0), (bot_x + h, y1), (bot_x - h, y1)], col)


def letter_v(x):
    a = x + THICK / 2
    bars = [_bar(a, a + SLANT, 0, 1, BLACK), _bar(a + 2 * SLANT, a + SLANT, 0, 1, GREY)]
    return bars, 2 * SLANT + THICK


def letter_a(x):
    a = x + THICK / 2
    bars = [_bar(a + SLANT, a, 0, 1, BLUE), _bar(a + SLANT, a + 2 * SLANT, 0, 1, VIOLET)]
    return bars, 2 * SLANT + THICK


def letter_m(x):
    a = x + THICK / 2
    bars = [
        _bar(a + SLANT, a, 0, 1, MAGENTA),
        _bar(a + SLANT, a + 2 * SLANT, 0, 1, PURPLE),
        _bar(a + 3 * SLANT, a + 2 * SLANT, 0, 1, MAGENTA),
        _bar(a + 3 * SLANT, a + 4 * SLANT, 0, 1, PURPLE),
    ]
    return bars, 4 * SLANT + THICK


def letter_c(x):
    # A chevron: in from the top right to the middle left, then out to the bottom right.
    a = x + THICK / 2
    run = SLANT * 1.35
    return [_bar(a + run, a, 0, 0.5, BLUE), _bar(a, a + run, 0.5, 1, VIOLET)], run + THICK


def letter_p(x):
    # A slanted stem with a chevron bowl on its upper part.
    a = x + THICK / 2
    stem_top = a + SLANT
    point = stem_top + SLANT * 1.15
    back = a + SLANT * 0.4  # the stem's centre at y = 0.6
    bars = [
        _bar(stem_top, a, 0, 1, BLACK),
        _bar(stem_top, point, 0, 0.3, GREY),
        _bar(point, back, 0.3, 0.6, GREY),
    ]
    return bars, (point - x) + THICK / 2


def _row(letters):
    x, shapes = 0.0, []
    for fn in letters:
        s, w = fn(x)
        shapes += s
        x += w + GAP
    return shapes, x - GAP


def build():
    rows = [_row([letter_v, letter_a, letter_m]), _row([letter_m, letter_c, letter_p])]
    width = max(w for _, w in rows)
    height = len(rows) + ROW_GAP * (len(rows) - 1)
    span = BOX[1] - BOX[0]
    k = span / max(width, height)
    oy = BOX[0] + (span - height * k) / 2
    out = [("rect", 6, 6, 122, 122, 22, TILE)]
    for i, (shapes, w) in enumerate(rows):
        ox = BOX[0] + (span - w * k) / 2
        y_off = oy + i * (1 + ROW_GAP) * k
        for _, pts, col in shapes:
            out.append(("poly", [(ox + px * k, y_off + py * k) for px, py in pts], col))
    return out


SHAPES = build()

SVG_HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="512" height="512"'
    ' role="img" aria-label="vam-mcp">'
)


def _n(v):
    """A coordinate for the SVG: two decimals at most, no trailing zeros."""
    return f"{round(v, 2):g}"


def svg():
    out = [SVG_HEAD, "  <title>vam-mcp</title>"]
    for sh in SHAPES:
        if sh[0] == "rect":
            _, x0, y0, x1, y1, r, fill = sh
            out.append(
                f'  <rect x="{_n(x0)}" y="{_n(y0)}" width="{_n(x1 - x0)}" height="{_n(y1 - y0)}"'
                f' rx="{_n(r)}" fill="{fill}"/>'
            )
        elif sh[0] == "poly":
            _, pts, fill = sh
            points = " ".join(f"{_n(x)},{_n(y)}" for x, y in pts)
            out.append(f'  <polygon points="{points}" fill="{fill}"/>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def png(size):
    ss = 4  # supersample for smooth edges
    k = size * ss / 128.0
    big = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    for sh in SHAPES:
        if sh[0] == "rect":
            _, x0, y0, x1, y1, r, fill = sh
            d.rounded_rectangle([x0 * k, y0 * k, x1 * k, y1 * k], radius=r * k, fill=fill)
        elif sh[0] == "poly":
            _, pts, fill = sh
            d.polygon([(x * k, y * k) for x, y in pts], fill=fill)
    return big.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    with open(os.path.join(OUT, "logo.svg"), "w", encoding="ascii", newline="\n") as f:
        f.write(svg())
    for n in (128, 256, 512, 1024):
        png(n).save(os.path.join(OUT, f"logo_{n}.png"))
    print("wrote logo.svg and logo_{128,256,512,1024}.png in", OUT)
