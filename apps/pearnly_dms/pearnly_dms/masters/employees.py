# -*- coding: utf-8 -*-
"""DMS 员工表取数 —— 顾问匹配的**精确层**：登录名 ↔ 员工。

为什么非要这张表：顾问下拉（bshsd `txtusers`，行是 `[id, code, name, tel]`）的 code 列是
**员工编号**，不是登录名。测试站两列相等只是录入习惯，真机上两者可以不同。拿登录名去比
code 列，在"编号 ≠ 登录名"的车行一律落空；**更坏的是** A 的编号恰好等于 B 的登录名时，
会把提成算到 B 头上。员工表是唯一带登录名的表，精确匹配只能走这里。

员工列表页未必对销售账号开放（可能 500 / 弹回登录页）。取不到就返回 `None`，
不得据此猜测员工身份；自动归属拒绝，明确指定且实时有效的顾问归属仍可使用。
配了 admin 凭据组时先借它重试一次（与客户档写操作用同一个懒切会话入口）。

照搬老产品 `services/erp/dms_employees.py`。
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Dict, List, Optional

from pearnly_dms.contracts.native_list import NATIVE_LIST_PAGE_SIZE, REFILL_PAGE_SIZE, page_cut, refill_pages

logger = logging.getLogger(__name__)

# Read every page; missing or repeated pages cannot become a partial identity map.
_LIST_PATH = "users/component/showdata.php"
# 每页 100：更大的页长翻页会被对方提前截短（`contracts/native_list`，2026-12-10）。
_LIST_BODY = {"sdtamt": str(NATIVE_LIST_PAGE_SIZE), "sdtpage": "1", "sd": "", "selcolsort": "1", "selcolsorttype": "1"}

_ROW_RE = re.compile(r'data-val="([^"]+)"')
_CELL_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)
_FIELDS = ("code", "login", "name")
# showdata 结果体前缀：有结果 `dt::` / 空结果 `ndt::`（同 _parse_customer_rows）。
# 认得出这两个，才敢把"没有行"判成"员工表没人"而不是"取数挂了"。
_LIST_MARKERS = ("dt::", "ndt::")


def _text(raw: str) -> str:
    """`<p>` 内文 → 纯文本；DMS 的空占位 `-` 归一成空串。"""
    value = html.unescape(re.sub(r"<.*?>", "", raw)).strip()
    return "" if value == "-" else value


def parse_employee_rows(body: str) -> Optional[List[Dict[str, str]]]:
    """员工列表 HTML 片段 → `[{"id", "code", "login", "name"}]`。

    一行 = 一个 `data-val="<员工id>"` 块，块内 `<p>` 按序是 编号 / 登录名 / 姓名。
    一个 `<p>` 都没有的 data-val 块不是员工行（分页/表头之类的控件），跳过。

    三种结果必须分得开：

    · 明确 `ndt::` → `[]`（员工表真的没人 / 搜索无结果）；
    · 有内容却一行都解不出 → `None`（错误页、被踢回登录页、或 DMS 换了模板）；
    · 正常解析 → 行列表。

    前者可以照常判"不在员工表"，后者只能退化到启发层。
    """
    text = (body or "").strip()
    if not text:
        return None
    marks = list(_ROW_RE.finditer(text))
    rows: List[Dict[str, str]] = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        cells = [_text(c) for c in _CELL_RE.findall(text[mark.end() : end])]
        if not any(cells):
            continue
        if len(cells) < len(_FIELDS) or not cells[1]:
            return None
        rows.append({"id": mark.group(1), **dict(zip(_FIELDS, cells))})
    if rows:
        return rows
    return [] if text.startswith('ndt::') else None


def fetch_employees(cl: Any) -> Optional[List[Dict[str, str]]]:
    """员工表全量；取数或解析失败 → `None`（退化信号，**别当成"员工表为空"**）。

    `cl` 是鸭子类型，只要 `_post_text`（和可选的 admin 会话入口）——
    本模块不 import 客户端任何东西，不然会成环（ops 会 import 它）。
    """
    rows = _fetch_once(cl)
    if rows is None:
        rows = _fetch_via_admin(cl)
    if rows is None:
        logger.warning("[dms employees] 员工表取不到；自动顾问归属不可用")
    return rows


def _page(cl: Any, page: int) -> Optional[List[Dict[str, str]]]:
    """一页员工。被对方渲染到一半断掉（`contracts/native_list`）就按小页重读同一段；小页也断 → None（整表作废）。"""
    body = cl._post_text(_LIST_PATH, {**_LIST_BODY, 'sdtpage': str(page)})
    if not page_cut(body):
        return parse_employee_rows(body)
    rows: List[Dict[str, str]] = []
    for small in refill_pages(page):
        body = cl._post_text(_LIST_PATH, {**_LIST_BODY, 'sdtamt': str(REFILL_PAGE_SIZE), 'sdtpage': str(small)})
        part = parse_employee_rows(body)
        if part is None or page_cut(body):
            return None
        rows.extend(part)
        if len(part) < REFILL_PAGE_SIZE:
            break
    return rows


def _fetch_once(cl: Any) -> Optional[List[Dict[str, str]]]:
    """当前会话拉一次。HTTP 非 200（`_post_text` 会抛）与格式异常同等对待。"""
    try:
        rows, seen = [], set()
        for page in range(1, 21):
            batch = _page(cl, page)
            if batch is None or any(row['id'] in seen for row in batch):
                return None
            ids = {row['id'] for row in batch}
            if len(ids) != len(batch):
                return None
            seen.update(ids)
            rows.extend(batch)
            if len(batch) < int(_LIST_BODY['sdtamt']):
                return rows
        return None
    except Exception:
        logger.debug("[dms employees] 当前会话取数失败", exc_info=True)
        return None


def _fetch_via_admin(cl: Any) -> Optional[List[Dict[str, str]]]:
    """借 admin 凭据组重试（销售账号常没有员工页权限）。没配 admin → 不重试。

    `_admin_transport` 只作"配没配"的判据，读它**不会**触发懒登录；
    真正切会话的是 `_writer_session`（admin 登录本身失败会从那里抛出来）。
    """
    if getattr(cl, "_admin_transport", None) is None:
        return None
    try:
        with cl._writer_session():
            return _fetch_once(cl)
    except Exception:
        logger.debug("[dms employees] admin 重试失败", exc_info=True)
        return None


def match_by_login(employees: Optional[List[dict]], username: str) -> Optional[Dict[str, str]]:
    """DMS 登录名 → 员工行（strip + casefold 精确比 login 列）。零/多命中 → `None`。

    **只比 login 列**：编号列（code）撞上别人的登录名，正是这一层要修的错配。
    多命中 = 员工表里有重复登录名，猜谁都可能把提成记到别人头上，一律弃权。
    """
    needle = (username or "").strip().casefold()
    if not needle:
        return None
    hits = [e for e in employees or [] if str(e.get("login") or "").strip().casefold() == needle]
    return hits[0] if len(hits) == 1 else None
