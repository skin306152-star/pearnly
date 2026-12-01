"""LINE 官方号里的「使用手册」：教程目录与两层卡片（多产品共用：ERP、Cowork、DMS 的 LINE 入口）。

用户 2026-12-01（第二版，三个产品统一）：点「使用手册」→ 选功能（分类，即使只有一类也出这一层）→ 选该功能下带编号的视频
→ 点视频**一律打开 YouTube**（行动作是 uri，直接开链接），不在 LINE 里播。加 / 换视频**不部署**：教程目录不进镜像，
是 R2 公开媒体域名上的一份 JSON（:data:`CATALOG_URL`，源文件在仓库 ``infrastructure/line-tutorials/<产品>.json``，经
``scripts/publish-line-tutorials.py`` 校验后上传）；服务端在有人点「使用手册」时才读（不定时拉取），缓存 :data:`CACHE_SECONDS`，
另存上一次读到的好版本 :data:`GOOD_SECONDS`。

目录形状（:func:`problems` 校验，上传脚本与服务端同一套规则）::

    {"version": 1,
     "categories": [{"cell": "collection",
                     "topics": [{"code": "cc",
                                 "title": {"th": "…", "zh": "…", "en": "…", "ja": "…"},
                                 "youtube": "https://youtu.be/…"}]}]}

- ``cell`` = 产品菜单上的一项（分类行的标题、图标、颜色取那一项，目录里不另写）；产品不认的格整类不显示。
- 一条主题一个 YouTube 地址，同一份目录里不重复；同一功能下主题键、各语言标题不重复（:func:`problems`）。
- 主题有 ``youtube`` 地址才显示；分类下没有可看的主题 → 分类不显示；一个都没有 → :func:`answer` 回 ``None``，产品回主菜单卡。
- 编号 = 主题在可看列表里的顺序（1 起）。

只用回复（免费），不推播；看手册不动会话（答题中点开，题由产品按原规则重出）。
本模块只依赖 Frappe（读缓存）与 requests（读目录），不导入任何产品。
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
FETCH_TIMEOUT = 2  # 在 webhook 里读（reply 令牌有时限）：慢就放弃，走上一次好版本 / 产品内置
MISS_SECONDS = 60  # 读失败后这么久内不再去读（R2 出问题时每次点都不再等）
LANGS = ("th", "zh", "en", "ja")
ACTION = "tut"
OPEN = "a=" + ACTION  # 富菜单第 6 格 / 菜单卡第 6 行 / 打「6」：出分类卡
TITLE_MAX = 60
URL_MAX = 1000  # LINE uri 动作的长度上限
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
    seen_cells, seen_links = set(), {}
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
        codes, titles = set(), {lang: set() for lang in LANGS}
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
            extra = set(topic) - {"code", "title", "youtube"}
            if extra:
                out.append(f"{at}: unknown field(s) {', '.join(sorted(extra))} (a topic is code, title and youtube)")
            youtube = topic.get("youtube", "")
            if youtube and not _https(youtube):
                out.append(f"{at}: youtube must be an https address of at most {URL_MAX} characters")
            elif youtube and urlparse(youtube).hostname not in YOUTUBE_HOSTS:
                out.append(f"{at}: youtube must be a youtube.com or youtu.be address")
            elif youtube:
                # 一条主题一个视频地址（用户 12-01「每个视频主题和跳转链接能否一对一」）
                if youtube in seen_links:
                    out.append(f"{at}: youtube {youtube} is already used by {seen_links[youtube]}")
                seen_links.setdefault(youtube, at)
            for lang in LANGS:
                text = (title or {}).get(lang) if isinstance(title, dict) else None
                if isinstance(text, str) and text.strip():
                    if text.strip() in titles[lang]:
                        out.append(f"{at}: title.{lang} repeats another topic of this category")
                    titles[lang].add(text.strip())
    return out


def _playable(topic) -> bool:
    return bool(topic.get("youtube"))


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
    """读 R2 上这个产品的目录：合格 → 目录；还没上传（404）、网络、超时、格式不对 → ``None``。"""
    import requests

    url = CATALOG_URL.format(product=product)
    try:
        response = requests.get(url, timeout=FETCH_TIMEOUT)
    except requests.RequestException as exc:
        logger.warning("[line tutorials] %s unreadable: %s", product, type(exc).__name__)
        return None
    if response.status_code == 404:
        logger.info("[line tutorials] %s catalog not uploaded yet", product)
        return None  # 还没上传 / 误删：当读不到（上一次好版本、产品内置照用）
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


def load(product, fetch: Callable[[str], Optional[dict]] = None, builtin: Optional[dict] = None) -> Optional[dict]:
    """这个产品的目录：读到了以 R2 为准（缓存 :data:`CACHE_SECONDS`）；读不到（网络、超时、格式不对、还没上传）用上一次好版本，
    没有好版本用产品给的内置目录 ``builtin``（DMS 有线上已在用的三条，主会话 12-01：改接后不能比原来差）；都没有 → ``None``。
    读失败后 :data:`MISS_SECONDS` 内不再去读，R2 出问题时不让每次点击都等超时。"""
    import frappe

    key = _KEY.format(product=product)
    cached = frappe.cache.get_value(key)
    if cached:
        return json.loads(cached)
    catalog = None if frappe.cache.get_value(key + ":miss") else (fetch or _fetch)(product)
    if catalog is None:
        frappe.cache.set_value(key + ":miss", "1", expires_in_sec=MISS_SECONDS)
        good = frappe.cache.get_value(key + ":good")
        return json.loads(good) if good else builtin
    text = json.dumps(catalog, ensure_ascii=False)
    frappe.cache.set_value(key, text, expires_in_sec=CACHE_SECONDS)
    frappe.cache.set_value(key + ":good", text, expires_in_sec=GOOD_SECONDS)
    return catalog


# ── 卡片 ──────────────────────────────────────────────────────────────────────
def is_action(data) -> bool:
    """ERP、Cowork 的「使用手册」按钮（``a=tut`` / ``a=tut&c=<格>``）；DMS 用它自己的动作码，见 ``pearnly_dms.menu.manual``。"""
    return data == OPEN or (data or "").startswith(OPEN + "&")


def chosen_cell(data) -> str:
    """``a=tut&c=<格>`` 里点的分类（没有 = 打开「使用手册」）。"""
    query = (data or "").split("&", 1)[1] if "&" in (data or "") else ""
    return (parse_qs(query).get("c") or [""])[0]


def answer(catalog, cells: Dict[str, Dict[str, Any]], *, cell="", lang, words: Dict[str, str], head_icon_url="",
           data_of: Callable[[str], str] = None) -> Optional[List[dict]]:
    """点「使用手册」（``cell`` 为空：分类卡）或某个分类（主题卡）的回复消息；目录里没有可看的内容、点的分类已不可看 → ``None``
    （产品回主菜单卡）。主题卡每一行点了直接打开 YouTube。

    ``cells``：格名 → ``{"title", "icon_url", "theme"}``（产品菜单那一项的标题、图标、配色）。
    ``words``：产品按收件人语言取好的字（``manual`` 卡片标题 / ``pick`` 分类卡副标题 / ``choose_topic`` 主题卡副标题）。
    ``data_of``：点分类的 postback 数据（DMS 用自己的动作码）；默认 ``a=tut&c=<格>``。"""
    available = shelves(catalog, cells)
    if not available:
        return None
    if not cell:
        data_of = data_of or (lambda name: f"{OPEN}&c={name}")
        items = [menu_card.item(icon_url=cells[name]["icon_url"], theme=cells[name]["theme"], title=cells[name]["title"],
                                action={"type": "postback", "data": data_of(name), "displayText": cells[name]["title"],
                                        "label": cells[name]["title"][:20]})
                 for name, _topics in available]
        return [menu_card.card(alt_text=words["manual"], title=words["manual"], subtitle=words["pick"], items=items,
                               head_icon_url=head_icon_url)]
    topics = dict(available).get(cell)
    if not topics:
        return None
    style = cells[cell]
    items = [menu_card.item(icon_url=style["icon_url"], theme=style["theme"], title=topic_title(topic, lang), num=str(number),
                            action={"type": "uri", "label": f"{number} {topic_title(topic, lang)}"[:20], "uri": topic["youtube"]})
             for number, topic in enumerate(topics, 1)]
    return [menu_card.card(alt_text=style["title"], title=style["title"], subtitle=words["choose_topic"], items=items,
                           head_icon_url=head_icon_url)]


__all__ = ["ACTION", "CATALOG_URL", "LANGS", "OPEN", "answer", "chosen_cell", "is_action", "load", "problems", "shelves",
           "topic_title"]
