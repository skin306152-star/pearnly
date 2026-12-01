"""LINE 官方号里的「使用手册」：教程目录、两层卡片与视频（多产品共用：ERP、Cowork 的 LINE 入口；DMS 第 6 项迁过来是后续小项）。

用户 2026-12-01：点「使用手册」→ 按功能分类（即使只有一类也出这一层）→ 点分类 → 带编号的视频主题 → 点一条在 LINE 里直接发这条视频，
主题填了 YouTube 地址再附一个「在 YouTube 观看」按钮。加 / 换视频**不部署**：教程目录不进镜像，是 R2 公开媒体域名上的一份 JSON
（:data:`CATALOG_URL`，源文件在仓库 ``content/line-tutorials/<产品>.json``，经 ``scripts/publish-line-tutorials.sh`` 校验后上传）；
服务端在有人点「使用手册」时才读（不定时拉取），缓存 :data:`CACHE_SECONDS`，另存上一次读到的好版本 :data:`GOOD_SECONDS`。

目录形状（:func:`problems` 校验，上传脚本与服务端同一套规则）::

    {"version": 1,
     "categories": [{"cell": "collection",
                     "topics": [{"code": "cc",
                                 "title": {"th": "…", "zh": "…", "en": "…", "ja": "…"},
                                 "video": "https://…/x.mp4", "preview": "https://…/x.jpg",
                                 "youtube": "https://youtu.be/…"}]}]}

- ``cell`` = 产品富菜单的功能格（分类行的标题、图标、颜色取那一格的声明，目录里不另写）；产品不认的格整类不显示。
- 主题有 ``video`` + ``preview``（LINE 视频消息）或 ``youtube`` 之一才可播；都没有 → 不显示；分类下没有可播主题 → 分类不显示；
  一个都没有 → :func:`answer` 回 ``None``，产品回主菜单卡（富菜单格子图只能随发布更新，入口照常在第 6 格，主会话 12-01）。
- 编号 = 主题在可播列表里的顺序（1 起）。

只用回复（免费），不推播；看手册不动会话（答题中点开，题由产品按原规则重出）。
本模块只依赖 Frappe（读缓存、取 ``frappe.local.lang``）与 requests（读目录），不导入任何产品。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from pearnly_core.line_ui import menu_card

logger = logging.getLogger(__name__)

CATALOG_URL = "https://media.pearnly.com/line-tutorials/{product}.json"
CACHE_SECONDS = 600  # 改了目录最多 10 分钟生效
GOOD_SECONDS = 86400  # 读不到时用上一次读到的好版本
FETCH_TIMEOUT = 3
LANGS = ("th", "zh", "en", "ja")
ACTION = "tut"
OPEN = "a=" + ACTION  # 富菜单第 6 格 / 菜单卡第 6 行 / 打「6」：出分类卡
TITLE_MAX = 60
URL_MAX = 2000  # LINE originalContentUrl / previewImageUrl / uri 的长度上限
CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,19}$")
YOUTUBE_HOSTS = frozenset({"youtu.be", "www.youtube.com", "youtube.com", "m.youtube.com"})
_KEY = "pearnly:line-tutorials:{product}"


# ── 目录：校验与筛选（纯函数） ─────────────────────────────────────────────────
def _https(url) -> bool:
    return (isinstance(url, str) and url.startswith("https://") and len(url) <= URL_MAX
            and not any(ch.isspace() for ch in url) and bool(urlparse(url).hostname))


def problems(catalog, cells=None) -> List[str]:
    """目录哪里不对（空列表 = 合格）。``cells`` 给了就同时核分类格是不是产品认的格（上传脚本传产品声明的功能格）。"""
    out = []
    if not isinstance(catalog, dict) or not isinstance(catalog.get("categories"), list):
        return ["catalog must be an object with a categories list"]
    if not isinstance(catalog.get("version"), int):
        out.append("version must be an integer")
    seen_cells = set()
    for index, category in enumerate(catalog["categories"], 1):
        where = f"category {index}"
        if not isinstance(category, dict) or not isinstance(category.get("topics"), list):
            out.append(f"{where}: needs cell and a topics list")
            continue
        cell = category.get("cell")
        if not isinstance(cell, str) or not cell:
            out.append(f"{where}: cell missing")
        elif cell in seen_cells:
            out.append(f"{where}: cell {cell} listed twice")
        elif cells is not None and cell not in cells:
            out.append(f"{where}: {cell} is not a menu cell of this product")
        seen_cells.add(cell)
        codes = set()
        for number, topic in enumerate(category["topics"], 1):
            at = f"{where} topic {number}"
            if not isinstance(topic, dict):
                out.append(f"{at}: must be an object")
                continue
            code = topic.get("code")
            if not isinstance(code, str) or not CODE.match(code):
                out.append(f"{at}: code must be 1-20 of a-z 0-9 -")
            elif code in codes:
                out.append(f"{at}: code {code} listed twice")
            codes.add(code)
            title = topic.get("title")
            for lang in LANGS:
                text = (title or {}).get(lang) if isinstance(title, dict) else None
                if not isinstance(text, str) or not text.strip() or len(text) > TITLE_MAX:
                    out.append(f"{at}: title.{lang} must be 1-{TITLE_MAX} characters")
            for field in ("video", "preview", "youtube"):
                value = topic.get(field, "")
                if value and not _https(value):
                    out.append(f"{at}: {field} must be an https address of at most {URL_MAX} characters")
            if bool(topic.get("video")) != bool(topic.get("preview")):
                out.append(f"{at}: video and preview go together (LINE needs a preview image)")
            if topic.get("youtube") and _https(topic["youtube"]) and urlparse(topic["youtube"]).hostname not in YOUTUBE_HOSTS:
                out.append(f"{at}: youtube must be a youtube.com or youtu.be address")
    return out


def _playable(topic) -> bool:
    return bool((topic.get("video") and topic.get("preview")) or topic.get("youtube"))


def shelves(catalog, cells) -> List[tuple]:
    """``[(cell, [可播主题…]), …]``：只留产品认的格、可播的主题、有可播主题的分类；顺序照目录。"""
    if not catalog or problems(catalog):
        return []
    out = []
    for category in catalog["categories"]:
        if category["cell"] not in cells:
            continue
        topics = [topic for topic in category["topics"] if _playable(topic)]
        if topics:
            out.append((category["cell"], topics))
    return out


def topic_title(topic, lang) -> str:
    title = topic["title"]
    return title.get(lang) or title.get("th") or title["en"]


# ── 读目录（服务端；有人点「使用手册」时才读） ─────────────────────────────────
def _fetch(product) -> Optional[dict]:
    """读 R2 上这个产品的目录：合格 → 目录；还没上传（404）→ 空目录；其余（网络、格式不对）→ ``None``。"""
    import requests

    url = CATALOG_URL.format(product=product)
    try:
        response = requests.get(url, timeout=FETCH_TIMEOUT)
    except requests.RequestException as exc:
        logger.warning("[line tutorials] %s unreadable: %s", product, type(exc).__name__)
        return None
    if response.status_code == 404:
        return {"version": 0, "categories": []}
    if response.status_code != 200:
        logger.warning("[line tutorials] %s HTTP %s", product, response.status_code)
        return None
    try:
        catalog = response.json()
    except ValueError:
        catalog = None
    found = problems(catalog)
    if found:
        logger.warning("[line tutorials] %s catalog rejected: %s", product, "; ".join(found[:3]))
        return None
    return catalog


def load(product, fetch: Callable[[str], Optional[dict]] = None) -> Optional[dict]:
    """这个产品的目录（缓存 :data:`CACHE_SECONDS`）；读不到用上一次好版本；从没读到过 → ``None``。"""
    import frappe

    key = _KEY.format(product=product)
    cached = frappe.cache.get_value(key)
    if cached:
        return json.loads(cached)
    catalog = (fetch or _fetch)(product)
    if catalog is None:
        good = frappe.cache.get_value(key + ":good")
        return json.loads(good) if good else None
    if not catalog["categories"]:
        # 目录文件不见了（404 当空目录）不冲掉上一次的好版本：误删时照常能看（这 10 分钟也按好版本回）
        good = frappe.cache.get_value(key + ":good")
        if good:
            frappe.cache.set_value(key, good, expires_in_sec=CACHE_SECONDS)
            return json.loads(good)
    text = json.dumps(catalog, ensure_ascii=False)
    frappe.cache.set_value(key, text, expires_in_sec=CACHE_SECONDS)
    if catalog["categories"]:
        frappe.cache.set_value(key + ":good", text, expires_in_sec=GOOD_SECONDS)
    return catalog


# ── 卡片与视频 ────────────────────────────────────────────────────────────────
def is_action(data) -> bool:
    return data == OPEN or (data or "").startswith(OPEN + "&")


def _data(cell="", code="") -> str:
    return OPEN + (f"&c={cell}" if cell else "") + (f"&t={code}" if code else "")


def answer(data, catalog, cells: Dict[str, Dict[str, Any]], *, lang, words: Dict[str, str],
           head_icon_url="") -> Optional[List[dict]]:
    """点「使用手册」/ 某个分类 / 某条主题的回复消息；目录里没有可播内容（或点的那一项已不可播）→ ``None``（产品回主菜单卡）。

    ``cells``：格名 → ``{"title", "icon_url", "theme"}``（产品富菜单那一格的标题、图标、配色）。
    ``words``：本模块用到的文字，由产品按收件人语言取好（``manual`` / ``pick`` / ``choose_topic`` / ``youtube``），
    词条在 ``pearnly_core`` 术语表。"""
    params = {key: values[0] for key, values in parse_qs((data or "").split("&", 1)[1] if "&" in (data or "") else "").items()}
    available = shelves(catalog, cells)
    if not available:
        return None
    cell, code = params.get("c") or "", params.get("t") or ""
    if not cell:
        items = [menu_card.item(icon_url=cells[name]["icon_url"], theme=cells[name]["theme"], title=cells[name]["title"],
                                action={"type": "postback", "data": _data(name), "displayText": cells[name]["title"],
                                        "label": cells[name]["title"][:20]})
                 for name, _topics in available]
        return [menu_card.card(alt_text=words["manual"], title=words["manual"], subtitle=words["pick"], items=items,
                               head_icon_url=head_icon_url)]
    topics = dict(available).get(cell)
    if not topics:
        return None
    if not code:
        style = cells[cell]
        items = []
        for number, topic in enumerate(topics, 1):
            title = topic_title(topic, lang)
            if topic.get("video"):
                action = {"type": "postback", "data": _data(cell, topic["code"]), "displayText": f"{number} {title}"[:300],
                          "label": f"{number} {title}"[:20]}
            else:  # 只有 YouTube：这一行点了直接打开 YouTube
                action = {"type": "uri", "label": f"{number} {title}"[:20], "uri": topic["youtube"]}
            items.append(menu_card.item(icon_url=style["icon_url"], theme=style["theme"], title=title, action=action,
                                        num=str(number)))
        return [menu_card.card(alt_text=style["title"], title=style["title"], subtitle=words["choose_topic"], items=items,
                               head_icon_url=head_icon_url)]
    topic = next((topic for topic in topics if topic["code"] == code and topic.get("video")), None)
    if topic is None:
        return None
    title = topic_title(topic, lang)
    out = [{"type": "video", "originalContentUrl": topic["video"], "previewImageUrl": topic["preview"]}]
    if topic.get("youtube"):
        out.append(youtube_card(title, topic["youtube"], words["youtube"], cells[cell]["theme"]["accent"]))
    return out


def youtube_card(title, url, label, accent) -> dict:
    """视频后那张小卡：主题标题 + 一个打开 YouTube 的按钮。"""
    return {"type": "flex", "altText": str(title)[:menu_card.ALT_TEXT_MAX],
            "contents": {"type": "bubble", "size": "kilo",
                         "body": {"type": "box", "layout": "vertical", "paddingAll": "14px",
                                  "contents": [{"type": "text", "text": str(title), "size": "sm", "weight": "bold", "wrap": True}]},
                         "footer": {"type": "box", "layout": "vertical", "paddingAll": "10px",
                                    "contents": [{"type": "button", "style": "primary", "height": "sm", "color": accent,
                                                  "action": {"type": "uri", "label": str(label)[:20], "uri": url}}]}}}


__all__ = ["ACTION", "CATALOG_URL", "LANGS", "OPEN", "answer", "is_action", "load", "problems", "shelves", "topic_title",
           "youtube_card"]
