# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Render the VaM MCP logo: two lines of plain type, white on black, as square PNGs.

usage: python branding/icon-gen/gen_logo.py   (writes branding/logo_<size>.png)
Needs Pillow and Windows' Bahnschrift font.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT = Path("C:/Windows/Fonts/bahnschrift.ttf")
LINES = ("VaM", "MCP")
SIZE = 1024
OUT = Path(__file__).resolve().parent.parent


def render() -> Image.Image:
    image = Image.new("L", (SIZE, SIZE), 0)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), 330)
    font.set_variation_by_name("Bold")
    boxes = [draw.textbbox((0, 0), line, font=font) for line in LINES]
    heights = [b[3] - b[1] for b in boxes]
    gap = 70
    y = (SIZE - sum(heights) - gap) // 2
    for line, box, height in zip(LINES, boxes, heights, strict=True):
        x = (SIZE - (box[2] - box[0])) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=font, fill=255)
        y += height + gap
    return image


def main() -> None:
    logo = render()
    for size in (1024, 512, 256, 128):
        logo.resize((size, size), Image.Resampling.LANCZOS).save(OUT / f"logo_{size}.png")


if __name__ == "__main__":
    main()
