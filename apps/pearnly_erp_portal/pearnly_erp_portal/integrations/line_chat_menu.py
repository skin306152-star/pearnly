"""ERP 官方号聊天里的菜单卡（用户 2026-12-01：「和 dms 一样的那种」；版式在共用的 `pearnly_core.line_ui.menu_card`）。

打「เมนู」、认不出的话、绑定成功时回（`handlers`）。项、顺序、点下去的动作与判据都取自底部富菜单（`line_menu.payload` /
`line_menu.wanted_variant`）：两处永远一致，没权限的项不画。标题、说明、颜色与格子图同一份声明（`TEXT` / `COLORS`，`scripts/render-line-menu-tiles.py`）；版式、顶部图标与标题、底部一句同 DMS 菜单卡，
图标从格子裁出（`scripts/render-line-menu-card-icons.py`）。
"""
import frappe
from frappe import _

from pearnly_core.line_ui import menu_card

from pearnly_erp_portal.integrations import line_menu

# 图标地址带 ?v=：换图标时一起改（LINE 按地址缓存图片，见 scripts/render-line-menu-card-icons.py）
ICON_VERSION = "2"  # 2：12-01 改成 DMS 样式的彩色线条图标
ICONS = "/assets/pearnly_erp_portal/images/line-menu/card/"


def card(user, title=None):
    """这个账号的菜单卡（一条 Flex 消息）；一项都没有 → ``None``（调用方回原来那句）。``title`` 换掉标题那句（如「请先选择类型」）。"""
    variant = line_menu.wanted_variant(user)
    if not variant:
        return None
    names = [name for name in line_menu.FUNCTIONS if name in variant.split("+")]
    areas = line_menu.payload(variant, getattr(frappe.local, "lang", None))["areas"]  # 与 names 同序
    site = frappe.utils.get_url().rstrip("/")
    items = [menu_card.item(icon_url=f"{site}{ICONS}{name}.png?v={ICON_VERSION}", theme=menu_card.theme(*line_menu.COLORS[name]),
                            title=_(line_menu.TEXT[name][0]), desc=_(line_menu.TEXT[name][1]), action=area["action"])
             for name, area in zip(names, areas)]
    return menu_card.card(alt_text=_("ERP menu"), title=title or _("Please choose a menu"),
                          subtitle=_("Choose an item to continue"), items=items,
                          hint=_("Type menu to bring up this menu any time"), head_icon_url=site + menu_card.HEAD_ICON)
