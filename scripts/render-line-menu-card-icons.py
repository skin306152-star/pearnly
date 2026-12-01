#!/usr/bin/env python3
"""Cut the ERP and Cowork LINE menu-card icons out of the rich-menu tiles.

The chat menu card (`pearnly_core.line_ui.menu_card`) shows the same icon as the
rich-menu cell it mirrors, so the icons are taken from the rendered tiles
(`render-line-menu-tiles.py`, `render-cowork-line-menu-tiles.py`) instead of
being drawn again. Re-run after re-rendering the tiles:

    docker run --rm --network none --entrypoint /home/frappe/frappe-bench/env/bin/python \
      -v "$PWD:/repo" <frappe image> /repo/scripts/render-line-menu-card-icons.py

Offline and idempotent; it only rewrites `public/images/line-menu/card/` of the two apps.
When an icon changes, bump the `?v=` of the icon address in `integrations/line_chat_menu.py`
and `line/chat_menu.py` in the same commit, or LINE keeps showing the cached old icon.
The icon is the part of the card above the title that differs from the card colour;
the card colour around it is made transparent (flood fill from the corners, so a
white glyph inside a filled icon stays white).
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / "apps"
PRODUCTS = {
    "pearnly_erp_portal": ("purchase", "sales", "stocktake", "collection"),
    "pearnly_cowork": ("intake", "stocktake", "work"),
}
ICON_BAND = (90, 110, 743, 470)  # above the title in every tile (833 x 843)
SIZE = 96
PADDING = 6


def icon(tile: Image.Image) -> Image.Image:
    tile = tile.convert("RGB")
    fill = tile.getpixel((ICON_BAND[0] + 10, ICON_BAND[1] + 10))
    band = tile.crop(ICON_BAND)
    diff = ImageChops.difference(band, Image.new("RGB", band.size, fill)).convert("L").point(lambda v: 255 if v > 24 else 0)
    left, top, right, bottom = diff.getbbox()
    side = max(right - left, bottom - top) + 2 * PADDING
    cx, cy = ICON_BAND[0] + (left + right) // 2, ICON_BAND[1] + (top + bottom) // 2
    square = tile.crop((cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side)).convert("RGBA")
    for corner in ((0, 0), (side - 1, 0), (0, side - 1), (side - 1, side - 1)):
        ImageDraw.floodfill(square, corner, (0, 0, 0, 0), thresh=60)
    return square.resize((SIZE, SIZE), Image.LANCZOS)


def main():
    for app, names in PRODUCTS.items():
        art = ROOT / app / app / "public/images/line-menu"
        out = art / "card"
        out.mkdir(exist_ok=True)
        for name in names:
            icon(Image.open(art / "tiles" / f"{name}-th.png")).save(out / f"{name}.png", optimize=True)


if __name__ == "__main__":
    main()
