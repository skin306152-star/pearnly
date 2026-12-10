# -*- coding: utf-8 -*-
"""DMS 原生列表接口（`<模块>/component/showdata.php`）每页可靠的行数。

2026-12-10 实测（DMS-TEST 地址「区」表，原生计数 7,364）：每页 100 行，74 页一条不少、
无重复；每页 200 / 250 / 300 / 500 行，翻到后面某页就提前变短，总共只拿到 4,304 / 3,241 /
2,078 / 903 行。从 10-22 起对方这样返回，ris 与 testdms 的地址组夜间回读因此每晚失败。
"不满一页就是最后一页"的读法会把这种截断当成正常结束，所以凡是要翻页读全的列表，
一律按这个页长读；只取第一页的搜索不受影响。

本模块只放常量，不 import 框架。
"""

import re

#: 翻页读全时每页的行数（原生页面默认也是 100）。
NATIVE_LIST_PAGE_SIZE = 100

#: 整页被 DMS 截断时，同一段按这个页长重读（必须整除 `NATIVE_LIST_PAGE_SIZE`，偏移才对得齐）。
#: 2026-12-10 ris：客户列表每页 100 行有 7 页渲染到第 25 行就断了（HTML 不闭合，只回 24 行，
#: 共少 532 个客户），邮编表第 21 页渲染到一半断掉；同一段按每页 25 行读是完整的。
REFILL_PAGE_SIZE = 25

_OPEN_DIV = re.compile(r"<div\b", re.I)
_CLOSE_DIV = re.compile(r"</div\s*>", re.I)


def page_cut(body) -> bool:
    """这一页是不是被对方渲染到一半断掉了（`<div>` 开闭对不上）。"""
    text = str(body or "")
    return len(_OPEN_DIV.findall(text)) != len(_CLOSE_DIV.findall(text))


def refill_pages(page: int, size: int = NATIVE_LIST_PAGE_SIZE):
    """第 `page` 页（每页 `size` 行）对应的小页号（每页 `REFILL_PAGE_SIZE` 行）。"""
    if size <= REFILL_PAGE_SIZE or size % REFILL_PAGE_SIZE:
        return range(0)
    per_page = size // REFILL_PAGE_SIZE
    return range((page - 1) * per_page + 1, page * per_page + 1)
