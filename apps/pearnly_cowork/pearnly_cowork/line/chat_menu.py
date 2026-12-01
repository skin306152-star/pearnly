"""Cowork 官方号聊天里的菜单卡（用户 2026-12-01：「和 dms 一样的那种」；版式在共用的 `pearnly_core.line_ui.menu_card`）。

打「เมนู」、认不出的话、绑定成功时回（`handlers`）。项、顺序、点下去的动作与判据都取自底部富菜单（`menu.payload` /
`menu.wanted_variant`）：两处永远一致，没权限的项不画。标题、说明与格子图同一份声明（`TEXT`，`scripts/render-cowork-line-menu-tiles.py`）；底部一句同 DMS 菜单卡，
图标从格子裁出（`scripts/render-line-menu-card-icons.py`）。
"""
import frappe
from frappe import _

from pearnly_core.line_ui import menu_card

from pearnly_cowork.line import menu

THEMES = {"intake": menu_card.THEME_BLUE, "stocktake": menu_card.THEME_ORANGE, "work": menu_card.THEME_PURPLE}
# 图标地址带 ?v=：换图标时一起改（LINE 按地址缓存图片，见 scripts/render-line-menu-card-icons.py）
ICON_VERSION = "1"
ICONS = "/assets/pearnly_cowork/images/line-menu/card/"


def card(user, title=None):
    """这个账号的菜单卡（一条 Flex 消息）；一项都没有 → ``None``（调用方回原来那句）。``title`` 换掉标题那句（如「请先选择类型」）。"""
    variant = menu.wanted_variant(user)
    if not variant:
        return None
    names = [name for name in menu.FUNCTIONS if name in variant.split("+")]
    areas = menu.payload(variant, getattr(frappe.local, "lang", None))["areas"]  # 与 names 同序
    base = frappe.utils.get_url().rstrip("/") + ICONS
    items = [menu_card.item(icon_url=f"{base}{name}.png?v={ICON_VERSION}", theme=THEMES[name], title=_(menu.TEXT[name][0]),
                            desc=_(menu.TEXT[name][1]), action=area["action"])
             for name, area in zip(names, areas)]
    return menu_card.card(alt_text=_("Cowork menu"), title=title or _("Choose what to do"), items=items,
                          hint=_("Type menu to bring up this menu any time"))
