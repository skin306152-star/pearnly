#!/usr/bin/env python3
"""Render the LINE rich-menu tiles of ERP and Cowork (one per cell and phone language), drawn one way
(`line_menu_tiles`; user 2026-12-01: Cowork's tiles look like ERP's and DMS's).

`integrations/line_menu.py` (ERP) and `line/menu.py` (Cowork) paste these tiles into a 2500x1686 menu for each
permission set and language when the menus are published, so the product image never needs fonts. The cells, their
wording and colours are declared once in those modules (`FUNCTIONS` / `TEXT` / `COLORS`), shared with the chat
menu card. Re-run after changing any of them or the cells' rows in `messages.tsv`, then re-run
`render-line-menu-card-icons.py`:

    docker run --rm --network none --entrypoint /home/frappe/frappe-bench/env/bin/python \
      -v "$PWD:/repo" <frappe image> /repo/scripts/render-line-menu-tiles.py

Offline and idempotent; it only rewrites `public/images/line-menu/tiles/` of the two apps (and `tiles/text.json`,
what was drawn, which `tests/test_line_menu_card.py` checks).
"""
import line_menu_tiles

PRODUCTS = {"pearnly_erp_portal": "integrations/line_menu.py", "pearnly_cowork": "line/menu.py"}


def main():
    for app, menu in PRODUCTS.items():
        line_menu_tiles.render(app, menu)


if __name__ == "__main__":
    main()
