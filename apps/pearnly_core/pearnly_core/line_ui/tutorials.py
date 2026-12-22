"""LINE 官方号里的「使用手册」：教程目录与两步快捷按钮（多产品共用：ERP、Cowork、DMS 的 LINE 入口）。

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
- 不对应菜单格的功能（如 ERP「仓库与库存」、Cowork「银行对账」，用户 12-02）写 ``"code"`` + 四语 ``"name"`` 代替 ``cell``::

      {"code": "warehouse", "name": {"th": "…", "zh": "…", "en": "…", "ja": "…"}, "topics": [...]}

  选功能那一步的名称取 ``name``；``code`` 不能与产品的菜单格同名（点功能的 postback 用同一个参数）。
- 一条主题一个 YouTube 地址，同一份目录里不重复；同一功能下主题键、各语言标题不重复（:func:`problems`）。
- 主题有 ``youtube`` 地址才显示；分类下没有可看的主题 → 分类不显示；一个都没有 → :func:`answer` 回 ``None``，产品回主菜单卡。
- 两步都是一条文字 + 快捷按钮，没有卡片（用户 12-02 晚）：打开「使用手册」回各功能（每个功能一个按钮，只有一个也出这一步），
  选了功能回该功能的主题（每条主题一个按钮，点了开 YouTube）。编号 = 在可看列表里的顺序（1 起）。
  有可看主题的功能最多 13 个、一个功能下可看的主题最多 13 条（LINE 快捷按钮上限），多了校验不过、上传不了，不会悄悄不显示。

只用回复（免费），不推播；看手册不动会话（答题中点开，两步后面都不接那道题：快捷按钮只挂在最后一条，主会话 12-03）。
本模块只依赖 Frappe（读缓存）与 requests（读目录），不导入任何产品。
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

CATALOG_URL = "https://media.pearnly.com/line-tutorials/{product}.json"
CACHE_SECONDS = 600  # 改了目录最多 10 分钟生效
GOOD_SECONDS = 86400  # 读不到时用上一次读到的好版本
FETCH_TIMEOUT = 2  # 在 webhook 里读（reply 令牌有时限）：慢就放弃，走上一次好版本 / 产品内置
SHOWN_SECONDS = 1800  # 「刚出的是手册列表」记多久（同 LINE 会话默认寿命 `line_session.DEFAULT_TTL_MINUTES`）
MISS_SECONDS = 60  # 读失败后这么久内不再去读（R2 出问题时每次点都不再等）
LANGS = ("th", "zh", "en", "ja")
ACTION = "tut"
OPEN = "a=" + ACTION  # 富菜单第 6 格 / 菜单卡第 6 行 / 打「6」：出选功能那一步
TITLE_MAX = 60
LABEL_MAX = 20  # LINE 按钮标签上限
QUICK_MAX = 13  # LINE 一条消息最多 13 个快捷按钮：一个功能下可看的主题不超过这个数（校验拦，上传不了）
URL_MAX = 1000  # LINE uri 动作的长度上限
CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,19}$")
YOUTUBE_HOSTS = frozenset({"youtu.be", "www.youtube.com", "youtube.com", "m.youtube.com"})
_KEY = "pearnly:line-tutorials:{product}"
_SHOWN = "pearnly:line-tutorials-shown:"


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
    seen_cells, seen_links, seen_names = set(), {}, {lang: set() for lang in LANGS}
    shown = sum(1 for category in catalog["categories"] if isinstance(category, dict) and isinstance(category.get("topics"), list)
                and any(isinstance(topic, dict) and topic.get("youtube") for topic in category["topics"]))
    if shown > QUICK_MAX:
        out.append(f"at most {QUICK_MAX} categories with a youtube address (one quick reply button each)")
    for index, category in enumerate(catalog["categories"], 1):
        where = f"category {index}"
        if not isinstance(category, dict) or not isinstance(category.get("topics"), list):
            out.append(f"{where}: needs cell (or code and name) and a topics list")
            continue
        extra = set(category) - {"cell", "code", "name", "topics"}
        if extra:
            out.append(f"{where}: unknown field(s) {', '.join(sorted(extra))} (a category is cell or code and name, and topics)")
        if "cell" in category and ("code" in category or "name" in category):
            out.append(f"{where}: use either cell (a menu cell) or code and name (a category of its own), not both")
            continue
        if "cell" in category or "code" not in category:
            cell = category.get("cell")
            if not isinstance(cell, str) or not cell:
                out.append(f"{where}: cell missing")
            elif cell in seen_cells:
                out.append(f"{where}: cell {cell} listed twice")
            elif cells is not None and cell not in cells:
                out.append(f"{where}: {cell} is not a menu cell of this product")
        else:
            cell = category.get("code")
            if not isinstance(cell, str) or not CODE.match(cell):
                out.append(f"{where}: code must be 1-20 of a-z 0-9 -")
            elif cell in seen_cells:
                out.append(f"{where}: code {cell} listed twice")
            elif cells is not None and cell in cells:
                out.append(f"{where}: code {cell} is a menu cell of this product (use cell instead)")
            name = category.get("name")
            for lang in LANGS:
                text = name.get(lang) if isinstance(name, dict) else None
                if not isinstance(text, str) or not text.strip() or len(text) > TITLE_MAX:
                    out.append(f"{where}: name.{lang} must be 1-{TITLE_MAX} characters")
                elif text.strip() in seen_names[lang]:
                    out.append(f"{where}: name.{lang} repeats another category")
                else:
                    seen_names[lang].add(text.strip())
        seen_cells.add(cell)
        codes, titles = set(), {lang: set() for lang in LANGS}
        if sum(1 for topic in category["topics"] if isinstance(topic, dict) and topic.get("youtube")) > QUICK_MAX:
            out.append(f"{where}: at most {QUICK_MAX} topics with a youtube address (one quick reply button each)")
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
    """``[(键, [可播主题…], 四语名或 None), …]``：菜单格分类只留产品认的格（键 = 格，名 None）；自带名的分类（键 = ``code``）
    与菜单格同名的不留；只留可播的主题、有可播主题的分类；顺序照目录。"""
    if not catalog or problems(catalog):
        return []
    out = []
    for category in catalog["categories"]:
        if "cell" in category:
            name, label = category["cell"], None
            if name not in cells:
                continue
        else:
            name, label = category["code"], category["name"]
            if name in cells:
                continue
        topics = [topic for topic in category["topics"] if _playable(topic)]
        if topics:
            out.append((name, topics, label))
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


# ── 回复 ──────────────────────────────────────────────────────────────────────
def is_action(data) -> bool:
    """ERP、Cowork 的「使用手册」按钮（``a=tut`` / ``a=tut&c=<格>``）；DMS 用它自己的动作码，见 ``pearnly_dms.menu.manual``。"""
    return data == OPEN or (data or "").startswith(OPEN + "&")


def chosen_cell(data) -> str:
    """``a=tut&c=<格>`` 里点的分类（没有 = 打开「使用手册」）。"""
    query = (data or "").split("&", 1)[1] if "&" in (data or "") else ""
    return (parse_qs(query).get("c") or [""])[0]


def open_data(cell="") -> str:
    """ERP、Cowork 打开「使用手册」（``cell`` 空）/ 某个功能的 postback 数据。"""
    return f"{OPEN}&c={cell}" if cell else OPEN


def answer(catalog, cells: Dict[str, Dict[str, Any]], *, cell="", lang, words: Dict[str, str],
           data_of: Callable[[str], str] = None, grouped: bool = True) -> Optional[List[dict]]:
    """点「使用手册」（``cell`` 为空：选功能）或某个功能（选主题）的回复消息；目录里没有可看的内容、点的功能已不可看 → ``None``
    （产品回主菜单卡）。两步都是一条文字 + 快捷按钮，没有卡片（用户 12-02 晚「两步都用快捷按钮」）：选功能的按钮点了进该功能，
    主题的按钮点了直接打开 YouTube；只有一个功能也先出选功能这一步。
    快捷按钮只挂在最后一条消息上：产品在这两步后面都不能再接别的消息（不重出答到一半的题，主会话 12-03）。

    ``cells``：格名 → ``{"title": …}``（产品菜单那一项的标题）；目录自带名的功能（不对应菜单格）标题取目录里的 ``name``。
    ``words``：产品按收件人语言取好的字（``pick`` 选功能那句 / ``choose_topic`` 选主题那句）。
    ``data_of``：点功能的 postback 数据（DMS 用自己的动作码）；默认 ``a=tut&c=<格>``。
    ``grouped``：产品自己声明使用手册分不分功能（ERP、Cowork 分；DMS 不分，用户 12-02「功能很少，就做汇总」）。不分时打开
    「使用手册」直接回全部可看的视频（按目录顺序连续编号，同选主题那一步）；超过 :data:`QUICK_MAX` 条放不下时
    仍出选功能那一步，不丢视频。点某个功能（旧按钮）照样出该功能的视频。"""
    available = shelves(catalog, cells)
    if not available:
        return None
    if not cell and not grouped:
        everything = [topic for _name, topics, _label in available for topic in topics]
        if len(everything) <= QUICK_MAX:
            return [_topics_message(everything, lang, words)]
    if not cell:
        data_of = data_of or open_data
        names = [(name, cells[name]["title"] if label is None else (label.get(lang) or label["th"]))
                 for name, _topics, label in available]
        return [_quick_message(words["pick"], [(title, {"type": "postback", "data": data_of(name), "displayText": title})
                                               for name, title in names])]
    found = [topics for name, topics, _label in available if name == cell]
    if not found:
        return None
    return [_topics_message(found[0], lang, words)]


def _quick_message(head, choices) -> dict:
    """一条文字（``head`` + 逐行「编号 完整名称」），下面是 LINE 原生快捷按钮，一行一个（标签「编号 名称」，最多 20 字、
    最多 13 个，见 :data:`QUICK_MAX`；目录校验保证不超过）。``choices`` = ``[(名称, 动作不含标签), …]``。"""
    lines = [head] + [f"{number} {title}" for number, (title, _action) in enumerate(choices, 1)]
    buttons = [{"type": "action", "action": dict(action, label=label_of(f"{number} {title}"))}
               for number, (title, action) in enumerate(choices, 1)]
    return {"type": "text", "text": "\n".join(lines), "quickReply": {"items": buttons[:QUICK_MAX]}}


def _topics_message(topics, lang, words) -> dict:
    """用户 12-02：选主题那一步，按钮点了直接开 YouTube（快捷按钮支持 URI 动作）。"""
    return _quick_message(words["choose_topic"], [(topic_title(topic, lang), {"type": "uri", "uri": topic["youtube"]})
                                                  for topic in topics])


# ── 手册列表出来后打序号（三个产品同一套，用户 12-22「都按建议」：DMS 能打，ERP、Cowork 补齐） ─────────────────────
def by_number(messages, number) -> Optional[dict]:
    """:func:`answer` 回的那张列表里第 ``number`` 条的按钮动作，另带 ``line``（那一行「编号 完整名称」）；不是序号、不在列表里 → ``None``。"""
    number = (number or "").strip()
    if not messages or not (number.isascii() and number.isdigit()):
        return None
    lines = str(messages[0].get("text") or "").split("\n")[1:]
    buttons = (messages[0].get("quickReply") or {}).get("items") or []
    index = int(number) - 1
    if not 0 <= index < min(len(buttons), len(lines)):
        return None
    return {**buttons[index]["action"], "line": lines[index]}


def link_message(action) -> dict:
    """打序号选了视频：回那一条的名称与 YouTube 链接（按钮能直接打开，打字只能给链接）。"""
    return {"type": "text", "text": action["line"] + "\n" + action["uri"]}


def remember_shown(line_user_id, cell="") -> None:
    """刚给这个人出的是手册列表（``cell`` 空 = 选功能那一步）：他接着打的序号认这张列表，不认菜单卡（ERP、Cowork；看手册不动会话，
    所以另记一笔。DMS 停在主菜单时记在会话里）。"""
    import frappe

    frappe.cache.set_value(_SHOWN + line_user_id, {"cell": cell or ""}, expires_in_sec=SHOWN_SECONDS)


def take_shown(line_user_id) -> Optional[str]:
    """取出并清掉那一笔：刚出的手册列表是哪一张（``""`` = 选功能那一步）；上一件事不是看手册 → ``None``。这个人每来一件事都取一次，
    中间做了别的（再出菜单、点别的格、发文件、答题），序号就不再认手册。"""
    import frappe

    cache = getattr(frappe, "cache", None)  # 拿不到缓存：只是打的序号照旧归菜单
    found = cache.get_value(_SHOWN + line_user_id) if cache is not None else None
    if not isinstance(found, dict):
        return None
    cache.delete_value(_SHOWN + line_user_id)
    return str(found.get("cell") or "")


def label_of(text, limit=LABEL_MAX) -> str:
    """按钮标签截到 ``limit`` 字，不截断在组合符中间（泰文上下标元音、声调符号是组合符，截断处后一个是组合符就连前面的字一起退掉）。"""
    if len(text) <= limit:
        return text
    cut = limit
    while cut > 0 and unicodedata.category(text[cut]).startswith("M"):
        cut -= 1
    return text[:cut].rstrip() or text[:limit]  # 退到空（全是组合符的怪标题）就照原样截：LINE 不收空标签


__all__ = ["ACTION", "CATALOG_URL", "LANGS", "OPEN", "answer", "by_number", "chosen_cell", "is_action", "link_message", "load", "open_data", "problems",
           "remember_shown", "shelves", "take_shown", "topic_title"]
