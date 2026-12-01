"""ERP 官方号聊天里的菜单卡（用户 2026-12-01：「和 dms 一样的那种」；版式在共用的 `pearnly_core.line_ui.menu_card`）。

打「เมนู」、认不出的话、绑定成功时回（`handlers`）。项、顺序、点下去的动作与判据都取自底部富菜单（`line_menu.payload` /
`line_menu.wanted_variant`）：两处永远一致，没权限的项不画。标题、说明同富菜单格子上画的字（`scripts/render-line-menu-tiles.py`），
图标从格子裁出（`scripts/render-line-menu-card-icons.py`）。
"""
import frappe
from frappe import _

from pearnly_core.line_ui import menu_card

from pearnly_erp_portal.integrations import line_menu

THEMES = {"purchase": menu_card.THEME_GREEN, "sales": menu_card.THEME_PURPLE,
          "stocktake": menu_card.THEME_ORANGE, "collection": menu_card.THEME_BLUE}
TEXT = {"purchase": ("Record purchases", "Receive documents and add stock"),
        "sales": ("Record sales", "Issue documents and deduct stock"),
        "stocktake": ("Stock count", "Count stock on the web"),
        "collection": ("Record collections", "Record customer payments")}
# 每项下面那行灰色说明（同富菜单格子上的小字）：等用户定（12-01 Q1），定了改成 True
DESCRIPTIONS = False
# 图标地址带 ?v=：换图标时一起改（LINE 按地址缓存图片，见 scripts/render-line-menu-card-icons.py）
ICON_VERSION = "1"
ICONS = "/assets/pearnly_erp_portal/images/line-menu/card/"


def card(user):
    """这个账号的菜单卡（一条 Flex 消息）；一项都没有 → ``None``（调用方回原来那句）。"""
    variant = line_menu.wanted_variant(user)
    if not variant:
        return None
    names = [name for name in line_menu.FUNCTIONS if name in variant.split("+")]
    areas = line_menu.payload(variant, getattr(frappe.local, "lang", None))["areas"]  # 与 names 同序
    base = frappe.utils.get_url().rstrip("/") + ICONS
    items = [menu_card.item(icon_url=f"{base}{name}.png?v={ICON_VERSION}", theme=THEMES[name], title=_(TEXT[name][0]),
                            desc=_(TEXT[name][1]) if DESCRIPTIONS else "", action=area["action"])
             for name, area in zip(names, areas)]
    return menu_card.card(alt_text=_("ERP menu"), title=_("Choose what to record"), items=items)
