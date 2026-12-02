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
    """卡片上这一项的编号 = 它在富菜单里的格子位置（`FUNCTIONS` 的顺序，从 1 起；「使用手册」是第 6 格），固定不随账号可见项重排（用户 12-01）。"""
    return str((line_menu.MANUAL_INDEX if name == line_menu.MANUAL else line_menu.FUNCTIONS.index(name)) + 1)


def cells() -> tuple:
    """卡片上可能出现的项，按格子位置：权限格 + 「使用手册」（`MANUAL_SHOWN` 时）。"""
    return line_menu.FUNCTIONS + ((line_menu.MANUAL,) if line_menu.MANUAL_SHOWN else ())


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
    认不出、没有这一格、此账号看不到这一项 → ``None``（调用方按认不出的话回卡）。「使用手册」（第 6 格）有菜单的人都看得到。"""
    wanted = (text or "").strip()
    if wanted.isascii() and wanted.isdigit():
        name = next((cell for cell in cells() if number(cell) == str(int(wanted))), "")
    else:
        name = next((cell for cell in cells() if wanted.casefold() in words(cell)), "") if wanted else ""
    variant = line_menu.wanted_variant(user)
    if not name or not variant or (name != line_menu.MANUAL and name not in variant.split("+")):
        return None
    language = getattr(frappe.local, "lang", None)
    if name == line_menu.MANUAL:
        return name, line_menu.payload(variant, language)["areas"][-1]["action"]
    return name, line_menu.payload(name, language)["areas"][0]["action"]


def card(user, title=None, only=None):
    """这个账号的菜单卡（一条 Flex 消息）；一项都没有 → ``None``（调用方回原来那句）。``title`` 换掉标题那句（如「请先选择类型」）；
    ``only`` 只放这一项（打编号选了打开网页的项时回它，点了即开）。"""
    variant = line_menu.wanted_variant(user)
    present = [name for name in variant.split("+") if name]
    if not present:
        return None
    # 富菜单这一套的各格（权限格按 `FUNCTIONS` 顺序，再是「使用手册」）与它们的动作，同序。换了标题的卡（「请先选择类型」）是让人选类型，
    # 不放「使用手册」那一行（动作照样按序对上：它在最后）
    names = [name for name in line_menu.FUNCTIONS if name in present] + ([line_menu.MANUAL] if line_menu.MANUAL_SHOWN and title is None else [])
    areas = line_menu.payload("+".join(present), getattr(frappe.local, "lang", None))["areas"]
    site = frappe.utils.get_url().rstrip("/")
    items = [menu_card.item(icon_url=f"{site}{ICONS}{name}.png?v={ICON_VERSION}", theme=menu_card.theme(*line_menu.COLORS[name]),
                            title=_(line_menu.TEXT[name][0]), desc=_(line_menu.TEXT[name][1]), num=number(name), action=area["action"])
             for name, area in zip(names, areas) if only is None or name == only]
    return menu_card.card(alt_text=_("ERP menu"), title=title or _("Please choose a menu"),
                          subtitle=_("Choose an item to continue"), items=items,
                          hint=_("Type menu to bring up this menu any time"), head_icon_url=site + menu_card.HEAD_ICON)


def tutorial(data):
    """点「使用手册」/ 某个分类（postback ``a=tut`` / ``a=tut&c=<格>``）的回复消息：分类卡 → 主题卡（每行点了打开 YouTube）；
    目录里没有可看的视频 → ``None``（调用方回主菜单卡）。分类行的标题、图标、配色取对应功能格（同一份声明），
    目录自带名的分类（不对应菜单格）用「使用手册」格的图标与配色，
    所有有菜单的人看到的分类都一样（不按权限过滤，同 DMS 第 6 项）。"""
    from pearnly_core.line_ui import tutorials

    site = frappe.utils.get_url().rstrip("/")
    cells = {name: {"title": _(line_menu.TEXT[name][0]), "icon_url": f"{site}{ICONS}{name}.png?v={ICON_VERSION}",
                    "theme": menu_card.theme(*line_menu.COLORS[name])} for name in line_menu.FUNCTIONS + (line_menu.MANUAL,)}
    other = cells.pop(line_menu.MANUAL)  # 不对应菜单格、目录自带名的分类用「使用手册」这一格的图标与配色（12-02）
    words = {"manual": _(line_menu.TEXT[line_menu.MANUAL][0]), "pick": _("Choose an item to continue"),
             "choose_topic": _("Choose a topic to play its video")}
    return tutorials.answer(tutorials.load("erp"), cells, cell=tutorials.chosen_cell(data),
                            lang=getattr(frappe.local, "lang", None) or "th", words=words, head_icon_url=site + menu_card.HEAD_ICON,
                            other=other)
