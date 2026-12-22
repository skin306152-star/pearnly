# -*- coding: utf-8 -*-
"""LINE 菜单第 6 项「คู่มือ」：直接列全部视频 → 打开 YouTube（共用 `pearnly_core.line_ui.tutorials`；DMS 声明不分功能，见 `GROUPED`）。

用户 2026-12-01（第二版）：ERP、Cowork、DMS 统一——点「使用手册」出功能分类卡，点分类出带编号的视频，点视频一律打开 YouTube，
不在 LINE 里播（原来的「6.0 / 6.1 / 6.2 快捷按钮 + LINE 视频消息」与站点配置 `pearnly_dms_manual_*` 已去掉）。
教程目录在 R2（`infrastructure/line-tutorials/dms.json` 校验后上传），加 / 换视频不部署；R2 读不到时用上一次好版本，
再没有就用这里内置的三条（:data:`BUILTIN`），不比改接前差；目录里确实没有可看的视频时回主菜单卡。

分类 = DMS 菜单上已有的项（标题、图标、配色同菜单卡那一行，不另造）：进入 DMS（网页设置）/ 客户资料 / 订车；
目录也可以有自带四语名的分类（不对应菜单项），用第 6 项的图标与配色。
条目码同时是 postback 的 ``item=``；10 月旧聊天里的「6.1 / 6.2」按钮（``item=customer`` / ``booking``）点了正好进对应分类，
「6.0」（``item=setup``）认不出 → 回全部视频。
用户 12-02：DMS 功能少，不要选功能这一步——点「คู่มือ」直接回一条文字（连续编号 + 完整标题）+ 快捷按钮，点了开 YouTube（`GROUPED`）。

**只用回覆（免费），不推播**；看手册**不动会话**：订车做到一半点开，回来接着做。
"""

from __future__ import annotations

from typing import Callable, Dict, Optional

from pearnly_dms import i18n
from pearnly_dms.line import cards
from pearnly_dms.line import out

# 使用手册分不分功能（共用件 `tutorials.answer` 的 `grouped`，产品自己声明）：用户 12-02「dms那边功能很少，就做汇总吧，
# 点使用手册，就出现各视频的按钮点击后跳转，就不要功能这一步了」——点「คู่มือ」直接回全部视频（连续编号 + 快捷按钮）。
# 目录里的分类照留（以后改回分功能只改这里）。
GROUPED = False
MANUAL = "manual"  # 菜单第 6 项（产品地图按它登记这一入口，同 ERP、Cowork 的 `MANUAL`）
# 分类 → (菜单卡上那一行的图标、配色名、标题词条)；顺序 = 分类卡上的顺序由目录决定
CELLS = {
    "portal": ("menu-3", "THEME_PURPLE", "TXT_MENU_ITEM3"),
    "customer": ("menu-1", "THEME_BLUE", "TXT_MENU_ITEM1"),
    "booking": ("menu-2", "THEME_PINK", "TXT_MENU_ITEM2"),
}


# 内置目录：线上 10 月起就能看的三条（主会话 12-01：改接后不能比原来差）。R2 目录从没读到过、或读失败且没有上一次好版本时用它；
# 读到了以 R2 为准（`infrastructure/line-tutorials/dms.json` 与这里同内容）。标题用原来的手册词条（四语在 DMS 术语表）。
BUILTIN = (
    ("portal", "setup", "dms.card.TXT_MANUAL_SETUP", "https://youtu.be/w6LfhValnQ8"),
    ("customer", "customer", "dms.card.TXT_MANUAL_CUSTOMER", "https://youtu.be/Exx-jFaG9KY"),
    ("booking", "booking", "dms.card.TXT_MANUAL_BOOKING", "https://youtu.be/YKyLuja5Ldg"),
)


def builtin() -> dict:
    return {"version": 0, "categories": [
        {"cell": cell, "topics": [{"code": code, "title": {lang: i18n.t(key, lang=lang) for lang in ("th", "zh", "en", "ja")},
                                   "youtube": url}]}
        for cell, code, key, url in BUILTIN]}


def cells() -> Dict[str, dict]:
    from pearnly_dms.menu import menu_cards

    base = menu_cards.icon_base()
    return {name: {"title": str(getattr(cards, title)), "icon_url": f"{base}/{icon}.png?v=1",
                   "theme": getattr(menu_cards, theme)}
            for name, (icon, theme, title) in CELLS.items()}


def messages(catalog, cell: str = "") -> Optional[list]:
    """「使用手册」（``cell`` 为空：全部视频，DMS 不分功能）或某个分类（旧按钮：该分类的视频）——一条文字 + 快捷按钮，
    点了打开 YouTube；没有可看的视频 → ``None``。"""
    from pearnly_core.line_ui import tutorials  # 用到时才导入：菜单层被各处导入，离线桩不一定带共用件

    return tutorials.answer(
        catalog, cells(), cell=cell, lang=i18n.line_lang(),
        words={"manual": str(cards.TXT_MANUAL_PICK), "pick": str(cards.TXT_MENU_PICK_SUB),
               "choose_topic": str(cards.TXT_MANUAL_PICK_SUB)},
        data_of=lambda name: cards._data(cards.ACT_MANUAL_VIDEO, item=name),
        grouped=GROUPED)


def open_number(reply_token: str, number: str, cell: str = "") -> bool:
    """手册列表出来后打了序号：回那一条的名称与 YouTube 链接（按钮能直接打开，打字只能给链接）。序号不在列表里回 False。"""
    from pearnly_core.line_ui import tutorials

    if not (number.isascii() and number.isdigit()):
        return False
    catalog = tutorials.load("dms", builtin=builtin())
    listed = ((messages(catalog, cell) or messages(catalog, "")) or [{}])[0]
    lines = str(listed.get("text") or "").split("\n")[1:]
    buttons = (listed.get("quickReply") or {}).get("items") or []
    index = int(number) - 1
    url = buttons[index]["action"].get("uri") if 0 <= index < min(len(buttons), len(lines)) else ""
    if not url:
        return False
    out.reply(reply_token, {"type": "text", "text": lines[index] + "\n" + url})
    return True


def open_manual(reply_token: str, menu: Callable[[], dict], cell: str = "") -> None:
    """回「使用手册」/ 某个分类；目录里没有可看的视频（或点的是已不在目录里的旧按钮分类，如 10 月的「6.0」）→
    点分类的回全部视频、开手册的回主菜单卡（``menu()``，按这个人的权限画）。只用回覆令牌。"""
    from pearnly_core.line_ui import tutorials

    catalog = tutorials.load("dms", builtin=builtin())
    reply = messages(catalog, cell)
    if reply is None and cell:
        reply = messages(catalog, "")
    out.reply(reply_token, (reply or [menu()])[0])  # 都只一条消息
