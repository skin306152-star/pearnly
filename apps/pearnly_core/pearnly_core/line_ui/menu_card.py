"""聊天里的菜单卡与菜单词（多产品共用：ERP、Cowork 的 LINE 入口；DMS 的 `menu/menu_cards.py` 是同一版式，迁过来是后续小项）。

纯函数，不碰站点与网络。只管排版与「这句话是不是叫菜单」：卡片上放哪几项、各项点了去哪、谁能看见，由产品自己声明
（ADR-009；ERP `integrations/line_menu.card`、Cowork `line/menu.card`，项与判据同各自的底部富菜单）。

版式照 DMS 菜单卡（用户 2026-12-01：「和 dms 一样的那种」）：标题区 + 整行可点的行卡（图标圆、粗体标题、可选的灰色说明、「›」），
可选的底部一句灰字。编号徽章可选（DMS 画 1/2/…；ERP、Cowork 不画，主会话 12-01 定）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

# 行卡配色（accent 箭头 / 编号 · soft 图标圆底 · border 卡边），与 DMS `menu_cards.THEME_*` 同值。
THEME_BLUE = {"accent": "#2f6bff", "soft": "#eaf0ff", "border": "#dfe7ff"}
THEME_PINK = {"accent": "#f25c6e", "soft": "#fdecef", "border": "#f9d9de"}
THEME_PURPLE = {"accent": "#7656d6", "soft": "#f0ebff", "border": "#e5dcff"}
THEME_GREEN = {"accent": "#198c6a", "soft": "#e8f7f1", "border": "#d3eee4"}
THEME_ORANGE = {"accent": "#c26a16", "soft": "#fff2e3", "border": "#f5dfc7"}
THEME_TEAL = {"accent": "#0f7c8c", "soft": "#e6f5f7", "border": "#cdeaee"}

# 叫菜单的词：用户手打的，整句（去空白、不分大小写）才算，不做前缀 —— 菜单词排在答题之前判，答题时打的名称、关键字
# （如客户「เมนา」）不能被吃成菜单。DMS 认的打错写法（เมน / เมนB，`pearnly_dms.line.commands`）这里不认：ERP、Cowork 认不出的话
# 本来就回菜单卡（兜底在所有答题处理器之后），打错也照样看到卡，不必在答题前抢。
MENU_WORDS = frozenset({"เมนู", "menu", "菜单", "菜單", "選單", "メニュー"})
ALT_TEXT_MAX = 400  # LINE Flex altText 上限


# 卡片顶部的图标（与 DMS 菜单卡同一张，放共用层：每个站点都装 pearnly_core）
HEAD_ICON = "/assets/pearnly_core/images/line-menu/menu-head.png?v=1"


def theme(accent: str, border: str) -> dict:
    """一项的配色：主色（箭头、编号）与描边取富菜单那一格（产品的 `COLORS`），图标圆底是主色调到一成浓度的浅色（同 DMS 的 soft）。"""
    channels = [int(accent[i:i + 2], 16) for i in (1, 3, 5)]
    soft = "#" + "".join(f"{round(255 - (255 - value) * 0.1):02x}" for value in channels)
    return {"accent": accent, "soft": soft, "border": border}


def is_menu_word(text: str) -> bool:
    return (text or "").strip().casefold() in MENU_WORDS


def _disc(icon_url: str, soft: str, size: str, img: str) -> Dict[str, Any]:
    return {"type": "box", "layout": "vertical", "width": size, "height": size, "cornerRadius": "999px",
            "backgroundColor": soft, "justifyContent": "center", "alignItems": "center",
            "contents": [{"type": "image", "url": icon_url, "size": img}]}


def item(*, icon_url: str, theme: Dict[str, str], title: str, action: Optional[Dict[str, Any]],
         desc: str = "", num: str = "") -> Dict[str, Any]:
    """整行可点的一项。``action`` 是 LINE 动作（postback / uri）；``None`` = 不可点（不画箭头）。"""
    accent = theme["accent"]
    texts = [{"type": "text", "text": str(title), "size": "sm", "weight": "bold", "color": "#1b1b2b", "wrap": True}]
    if desc:
        texts.append({"type": "text", "text": str(desc), "size": "xxs", "color": "#8a8a8a", "wrap": True, "margin": "xs"})
    contents = [_disc(icon_url, theme["soft"], "46px", "26px")]
    if num:
        contents.append({"type": "text", "text": str(num), "size": "xxl", "weight": "bold", "color": accent,
                         "flex": 0, "gravity": "center"})
    contents.append({"type": "box", "layout": "vertical", "flex": 1, "justifyContent": "center", "contents": texts})
    row = {"type": "box", "layout": "horizontal", "spacing": "md", "margin": "md", "cornerRadius": "14px",
           "borderColor": theme["border"], "borderWidth": "1px", "paddingAll": "14px", "alignItems": "center",
           "contents": contents}
    if action:
        row["action"] = action
        contents.append({"type": "text", "text": "›", "size": "xl", "color": accent, "flex": 0, "gravity": "center"})
    return row


def card(*, alt_text: str, title: str, items: Iterable[Dict[str, Any]], subtitle: str = "", hint: str = "",
         head_icon_url: str = "") -> Dict[str, Any]:
    """菜单卡（一条 Flex 消息）：标题区（可选图标、可选副标题）+ 分隔线 + 各项 + 可选底部一句。"""
    texts = [{"type": "text", "text": str(title), "size": "sm", "weight": "bold", "wrap": True}]
    if subtitle:
        texts.append({"type": "text", "text": str(subtitle), "size": "xxs", "color": "#8a8a8a", "wrap": True, "margin": "xs"})
    head_contents = [_disc(head_icon_url, "#eaf0ff", "40px", "22px")] if head_icon_url else []
    head_contents.append({"type": "box", "layout": "vertical", "flex": 1, "contents": texts})
    contents = [{"type": "box", "layout": "horizontal", "spacing": "md", "alignItems": "center", "contents": head_contents},
                {"type": "separator", "margin": "lg", "color": "#eeeef4"}, *items]
    if hint:
        contents.append({"type": "text", "text": str(hint), "size": "xxs", "color": "#aaaaaa", "align": "center",
                         "wrap": True, "margin": "lg"})
    return {"type": "flex", "altText": str(alt_text)[:ALT_TEXT_MAX],
            "contents": {"type": "bubble", "body": {"type": "box", "layout": "vertical", "paddingAll": "16px",
                                                    "contents": contents}}}
