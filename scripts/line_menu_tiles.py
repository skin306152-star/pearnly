"""One way to draw the LINE rich-menu tiles of ERP and Cowork (user 2026-12-01: Cowork's tiles look like ERP's and DMS's).

White card with a thin coloured border, a coloured rounded-square icon with a white line drawing, the title in the
cell colour and a grey subtitle; locked cells are the grey card with the lock. The cells, their order, wording and
colours come from each product's rich-menu module (`FUNCTIONS` / `TEXT` / `COLORS`, read by `line_menu_text`); only
how each icon is drawn lives here. Fonts are the open fonts shipped in the Frappe image (Loma, WenQuanYi Zen Hei,
IPAGothic, DejaVu). Purchase and sales icons and the lock are cut from the old `pearnly-erp-v1` menu
(`pearnly_erp_portal/public/images/line-menu/line-menu-source.png`); the other icons are drawn at 4x and reduced.
"""
from pathlib import Path

import line_menu_text

from PIL import Image, ImageDraw, ImageFont

APPS = Path(__file__).resolve().parents[1] / "apps"
SOURCE = APPS / "pearnly_erp_portal/pearnly_erp_portal/public/images/line-menu/line-menu-source.png"
TILE = (833, 843)
BACKGROUND = "#FAF9FC"
CARD = (44, 44, 799, 799)
LANGS = line_menu_text.LANGS
FONTS = {
    "th": ("/usr/share/fonts/opentype/tlwg/Loma-Bold.otf", "/usr/share/fonts/opentype/tlwg/Loma.otf", 0),
    "zh": ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 2),
    "ja": ("/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf", "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf", 2),
    "en": ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
}
# cell -> icon box in the old ERP menu image (cut as is), or the name of a drawn icon below
ICONS = {
    "purchase": (290, 184, 544, 438),
    "sales": (1124, 184, 1378, 438),
    "stocktake": "clipboard",
    "collection": "banknote",
    "intake": "document",
    "work": "kanban",
    "manual": "play",
}
LOCK_BOX = (2003, 240, 2163, 435)
LOCKED_CARD, SUBTITLE = "#ECEAF2", "#6F6A80"


def base(fill, border=None):
    image = Image.new("RGB", TILE, BACKGROUND)
    ImageDraw.Draw(image).rounded_rectangle(CARD, radius=48, fill=fill, outline=border,
                                            width=4 if border else 0)
    return image


def _square(color, size, paint):
    """Rounded square in the cell colour with a white drawing, drawn at 4x and reduced."""
    scale = 4
    big = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)
    s = lambda value: int(value * scale)  # noqa: E731
    draw.rounded_rectangle((s(6), s(6), s(248), s(248)), radius=s(58), fill=color)
    paint(draw, s, "#FFFFFF")
    return big.resize((size, size), Image.LANCZOS)


def clipboard(draw, s, white):
    """Clipboard with ticks (stock count; the old ERP menu had no stocktake tile)."""
    line = s(11)
    draw.rounded_rectangle((s(70), s(60), s(184), s(210)), radius=s(14), outline=white, width=line)
    draw.rounded_rectangle((s(100), s(44), s(154), s(76)), radius=s(8), fill=white)
    for y in (108, 146, 184):
        draw.line((s(88), s(y), s(100), s(y + 11), s(118), s(y - 8)), fill=white, width=s(9), joint="curve")
        draw.line((s(130), s(y + 2), s(166), s(y + 2)), fill=white, width=s(9))


def banknote(draw, s, white):
    """Banknote with a coin (collections, 2026-11-11)."""
    draw.rounded_rectangle((s(46), s(78), s(208), s(170)), radius=s(14), outline=white, width=s(11))
    draw.ellipse((s(102), s(99), s(152), s(149)), outline=white, width=s(10))
    draw.ellipse((s(68), s(118), s(82), s(132)), fill=white)
    draw.ellipse((s(172), s(118), s(186), s(132)), fill=white)
    draw.line((s(62), s(196), s(192), s(196)), fill=white, width=s(11))


def document(draw, s, white):
    """Document with an arrow out (send documents to ERP, Cowork)."""
    draw.rounded_rectangle((s(62), s(48), s(164), s(206)), radius=s(14), outline=white, width=s(11))
    for y, right in ((92, 132), (124, 132), (156, 112)):
        draw.line((s(88), s(y), s(right), s(y)), fill=white, width=s(10))
    draw.line((s(150), s(170), s(206), s(170)), fill=white, width=s(11))
    draw.polygon([(s(194), s(150)), (s(216), s(170)), (s(194), s(190))], fill=white)


def kanban(draw, s, white):
    """Lucide `square-kanban` (the web sidebar's Task Management icon): frame and three bars."""
    draw.rounded_rectangle((s(56), s(56), s(198), s(198)), radius=s(18), outline=white, width=s(12))
    for x, bottom in ((94, 140), (127, 116), (160, 158)):
        draw.line((s(x), s(92), s(x), s(bottom)), fill=white, width=s(12))
        for y in (92, bottom):
            draw.ellipse((s(x) - s(6), s(y) - s(6), s(x) + s(6), s(y) + s(6)), fill=white)


def play(draw, s, white):
    """Video frame with a play triangle (user manual: tutorial videos, 2026-12-01)."""
    draw.rounded_rectangle((s(46), s(66), s(208), s(184)), radius=s(18), outline=white, width=s(11))
    draw.polygon([(s(108), s(96)), (s(108), s(154)), (s(156), s(125))], fill=white)
    draw.line((s(80), s(206), s(174), s(206)), fill=white, width=s(11))


def icon(name, accent, source):
    kind = ICONS[name]
    if isinstance(kind, tuple):
        return source.crop(kind)
    return _square(accent, 254, globals()[kind])


def text(draw, y, value, font, fill, stroke):
    draw.text((TILE[0] // 2 - 6, y), value, font=font, fill=fill, anchor="mm",
              stroke_width=stroke, stroke_fill=fill)


def fit(path, size, value, limit=700):
    while True:
        font = ImageFont.truetype(path, size)
        if font.getlength(value) <= limit or size <= 20:
            return font
        size -= 2


def render(app: str, menu: str) -> None:
    """Draw every cell of one product in every language, the locked tile, and `tiles/text.json`."""
    root = APPS / app / app
    out = root / "public/images/line-menu/tiles"
    functions, declared = line_menu_text.declared(root / menu)
    colors = line_menu_text.colors(root / menu)
    assert set(functions) == set(declared) == set(colors) <= set(ICONS), f"{menu}: FUNCTIONS / TEXT / COLORS must list the same cells"
    drawn = line_menu_text.wording(declared, line_menu_text.glossary(root / "i18n/messages.tsv"))
    source = Image.open(SOURCE).convert("RGB")
    out.mkdir(exist_ok=True)
    for name in functions:
        accent, border = colors[name]
        picture = icon(name, accent, source)
        for lang in LANGS:
            bold, regular, stroke = FONTS[lang]
            image = base("#FFFFFF", border)
            if picture.mode == "RGBA":
                image.paste(picture, (TILE[0] // 2 - 6 - picture.width // 2, 190), picture)
            else:
                image.paste(picture, (TILE[0] // 2 - 6 - picture.width // 2, 184))
            draw = ImageDraw.Draw(image)
            head, sub = drawn[name][lang]
            text(draw, 548, head, fit(bold, 64, head), accent, stroke)
            text(draw, 644, sub, fit(regular, 36, sub, 660), SUBTITLE, 0)
            image.save(out / f"{name}-{lang}.png", optimize=True)
    locked = base(LOCKED_CARD)
    lock = source.crop(LOCK_BOX)
    locked.paste(lock, (TILE[0] // 2 - 6 - lock.width // 2, TILE[1] // 2 - 22 - lock.height // 2))
    locked.save(out / "locked.png", optimize=True)
    line_menu_text.write_manifest(out, drawn)
