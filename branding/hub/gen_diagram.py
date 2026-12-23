# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The README's diagram: how the pieces connect.

The AI app, the vam-mcp hub and the BepInEx plugin in VaM, in blue,
magenta and violet on a dark background.
Writes branding/hub/01_how_it_connects.png (1200x520). Needs Pillow.
    python branding/hub/gen_diagram.py
"""

import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(os.path.dirname(HERE), "logo_256.png")

BG = (24, 26, 32)
BOX = (38, 44, 56)
EDGE = (70, 80, 100)
TILE = (44, 40, 78)  # the vam-mcp box: a dark violet under VaM's blue outline
ACCENT = (239, 56, 239)  # arrows and labels: VaM's magenta
BLUE = (57, 123, 244)  # VaM's blue
TXT = (236, 238, 242)
DIM = (165, 172, 186)


def font(size, bold=False):
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(os.path.join("C:/Windows/Fonts", name), size)


def box(d, x0, y0, x1, y1, title, lines, fill=BOX, outline=EDGE):
    d.rounded_rectangle([x0, y0, x1, y1], radius=18, fill=fill, outline=outline, width=3)
    d.text(((x0 + x1) / 2, y0 + 34), title, font=font(30, True), fill=TXT, anchor="mm")
    y = y0 + 82
    for ln in lines:
        d.text(((x0 + x1) / 2, y), ln, font=font(22), fill=DIM, anchor="mm")
        y += 32


def arrow(d, x0, x1, y, label, both=False):
    d.line([(x0, y), (x1, y)], fill=ACCENT, width=6)
    d.polygon([(x1, y), (x1 - 18, y - 12), (x1 - 18, y + 12)], fill=ACCENT)
    if both:
        d.polygon([(x0, y), (x0 + 18, y - 12), (x0 + 18, y + 12)], fill=ACCENT)
    d.text(((x0 + x1) / 2, y - 26), label, font=font(20, True), fill=ACCENT, anchor="mm")


def main():
    W, H = 1200, 520
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.text(
        (W / 2, 46),
        "Two pieces on your PC, talking to each other",
        font=font(34, True),
        fill=TXT,
        anchor="mm",
    )

    box(
        d,
        40,
        120,
        340,
        380,
        "Your AI app",
        ["Claude Code,", "Claude Desktop", "or another", "MCP client"],
    )
    box(
        d,
        450,
        120,
        750,
        380,
        "vam-mcp",
        ["the tools and the", "safety rules; your", "AI app starts it"],
        fill=TILE,
        outline=BLUE,
    )
    box(
        d,
        860,
        120,
        1160,
        380,
        "VaM",
        ["VamMcpBridge.dll", "in BepInEx/plugins", "does the work", "inside the game"],
    )
    arrow(d, 345, 445, 250, "MCP", both=True)
    arrow(d, 755, 855, 250, "link", both=True)

    logo = Image.open(LOGO).convert("RGBA").resize((56, 56), Image.LANCZOS)
    im.paste(logo, (572, 300), logo)

    d.text(
        (W / 2, 430),
        "The link between vam-mcp and VaM stays on your PC, "
        "and VaM's half needs a token to use it.",
        font=font(22),
        fill=DIM,
        anchor="mm",
    )
    d.text(
        (W / 2, 466),
        "What your AI app does with the replies (screenshots too) "
        "depends on the app and its model.",
        font=font(22),
        fill=DIM,
        anchor="mm",
    )
    out = os.path.join(HERE, "01_how_it_connects.png")
    im.save(out)
    print("wrote", out)


if __name__ == "__main__":
    main()
