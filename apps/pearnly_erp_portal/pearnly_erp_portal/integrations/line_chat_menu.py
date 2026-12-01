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


def number(name) -> str:
    """卡片上这一项的编号 = 它在富菜单里的格子位置（`FUNCTIONS` 的顺序，从 1 起），固定不随账号可见项重排（用户 12-01）。"""
    return str(line_menu.FUNCTIONS.index(name) + 1)


def words(name) -> set:
    """手打就等于点这一格的字：这一格的标题（四语，同格子图、卡片、富菜单点下去显示的字）与旧叫法，不分大小写。"""
    msgids = [line_menu.TEXT[name][0]]
    if name in line_menu.LABELS:  # 12-01 以前富菜单点下去显示的旧字（ซื้อ / ขาย / รับชำระหนี้ …），用户还会手打
        msgids.append(line_menu.LABELS[name])
    words = {str(_(msgid, lang=language)).strip().casefold() for msgid in msgids for language in line_menu.LANGUAGES}
    words |= {msgid.casefold() for msgid in msgids}
    from pearnly_erp_portal.integrations import line_flow

    words |= {word.casefold() for word, cell in line_flow.DIRECTION_WORDS.items() if cell == name}  # 原有手打方向词
    return {word for word in words if word}


def chosen(user, text):
    """打的是卡片上的编号或某一格的字（:func:`words`）：(项名, 点这一项的动作)；动作与富菜单那一格、卡片那一行同一个。
    认不出、没有这一格、此账号看不到这一项 → ``None``（调用方按认不出的话回卡）。"""
    wanted = (text or "").strip()
    if wanted.isascii() and wanted.isdigit():
        index = int(wanted) - 1
        name = line_menu.FUNCTIONS[index] if 0 <= index < len(line_menu.FUNCTIONS) else ""
    else:
        name = next((cell for cell in line_menu.FUNCTIONS if wanted.casefold() in words(cell)), "") if wanted else ""
    if not name or name not in line_menu.wanted_variant(user).split("+"):
        return None
    return name, line_menu.payload(name, getattr(frappe.local, "lang", None))["areas"][0]["action"]


def card(user, title=None, only=None):
    """这个账号的菜单卡（一条 Flex 消息）；一项都没有 → ``None``（调用方回原来那句）。``title`` 换掉标题那句（如「请先选择类型」）；
    ``only`` 只放这一项（打编号选了打开网页的项时回它，点了即开）。"""
    variant = line_menu.wanted_variant(user)
    present = [name for name in variant.split("+") if name and (only is None or name == only)]
    if not present:
        return None
    names = [name for name in line_menu.FUNCTIONS if name in present]
    areas = line_menu.payload("+".join(names), getattr(frappe.local, "lang", None))["areas"]  # 与 names 同序
    site = frappe.utils.get_url().rstrip("/")
    items = [menu_card.item(icon_url=f"{site}{ICONS}{name}.png?v={ICON_VERSION}", theme=menu_card.theme(*line_menu.COLORS[name]),
                            title=_(line_menu.TEXT[name][0]), desc=_(line_menu.TEXT[name][1]), num=number(name), action=area["action"])
             for name, area in zip(names, areas)]
    return menu_card.card(alt_text=_("ERP menu"), title=title or _("Please choose a menu"),
                          subtitle=_("Choose an item to continue"), items=items,
                          hint=_("Type menu to bring up this menu any time"), head_icon_url=site + menu_card.HEAD_ICON)
