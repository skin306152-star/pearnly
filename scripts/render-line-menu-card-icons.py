#!/usr/bin/env python3
"""Make the ERP and Cowork LINE menu-card icons from the rich-menu tiles.

The chat menu card (`pearnly_core.line_ui.menu_card`) shows the same icon as the
rich-menu cell it mirrors, so the icons are taken from the rendered tiles
(`render-line-menu-tiles.py`, `render-cowork-line-menu-tiles.py`) instead of
being drawn again. Re-run after re-rendering the tiles:

    docker run --rm --network none --entrypoint /home/frappe/frappe-bench/env/bin/python \
      -v "$PWD:/repo" <frappe image> /repo/scripts/render-line-menu-card-icons.py

Offline and idempotent; it only rewrites `public/images/line-menu/card/` of the two apps.
When an icon changes, bump the `?v=` of the icon address in `integrations/line_chat_menu.py`
and `line/chat_menu.py` in the same commit, or LINE keeps showing the cached old icon.
Like the DMS menu card, the card shows the icon's drawing in the cell colour on a light disc: the white drawing
inside the tile's coloured square is taken as the shape (its whiteness becomes the opacity) and painted in the
cell's accent from `COLORS`; the square itself is dropped.
"""
from pathlib import Path

import line_menu_text

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / "apps"
PRODUCTS = {"pearnly_erp_portal": "integrations/line_menu.py", "pearnly_cowork": "line/menu.py"}
ICON_BAND = (90, 110, 743, 470)  # above the title in every tile (833 x 843)
SIZE = 96
PADDING = 4


def square(tile: Image.Image) -> Image.Image:
    """The coloured icon square of a tile (the part above the title that differs from the white card)."""
    tile = tile.convert("RGB")
    fill = tile.getpixel((ICON_BAND[0] + 10, ICON_BAND[1] + 10))
    band = tile.crop(ICON_BAND)
    diff = ImageChops.difference(band, Image.new("RGB", band.size, fill)).convert("L").point(lambda v: 255 if v > 24 else 0)
    left, top, right, bottom = diff.getbbox()
    return band.crop((left, top, right, bottom))


def drawing(box: Image.Image, accent: str) -> Image.Image:
    """The white drawing inside the square, in the accent colour on a transparent square image."""
    width, height = box.size
    pixels = box.load()
    counts = {}
    for x in range(width // 4, width * 3 // 4, 2):
        for y in range(height // 4, height * 3 // 4, 2):
            if min(pixels[x, y]) < 200:
                counts[pixels[x, y]] = counts.get(pixels[x, y], 0) + 1
    floor = sum(max(counts, key=counts.get)) / 3  # the square's own colour: its most common dark pixel
    red, green, blue = (int(accent[i:i + 2], 16) for i in (1, 3, 5))
    out = Image.new("RGBA", box.size, (0, 0, 0, 0))
    target = out.load()
    # inside of the square: its rounded outline (radius about 0.3 of the side, a little larger than the tiles draw it), 5 px in,
    # so the white card around the corners is not taken for the drawing
    inside = Image.new("L", box.size, 0)
    ImageDraw.Draw(inside).rounded_rectangle((5, 5, width - 6, height - 6), radius=int(width * 0.3), fill=255)
    mask = inside.load()
    for x in range(width):
        for y in range(height):
            level = (sum(pixels[x, y]) / 3 - floor) / (255 - floor)
            level = (level - 0.3) / 0.7  # the old ERP icons' squares are not one flat colour: ignore the faint shades
            if mask[x, y] and level > 0:
                target[x, y] = (red, green, blue, min(255, int(level * 255)))
    left, top, right, bottom = out.getbbox()
    side = max(right - left, bottom - top) + 2 * PADDING
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(out.crop((left, top, right, bottom)), ((side - (right - left)) // 2, (side - (bottom - top)) // 2))
    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def main():
    for app, menu in PRODUCTS.items():
        root = ROOT / app / app
        art = root / "public/images/line-menu"
        out = art / "card"
        out.mkdir(exist_ok=True)
        functions, _text = line_menu_text.declared(root / menu)
        colors = line_menu_text.colors(root / menu)
        for name in functions:
            tile = Image.open(art / "tiles" / f"{name}-th.png")
            drawing(square(tile), colors[name][0]).save(out / f"{name}.png", optimize=True)


if __name__ == "__main__":
    main()
