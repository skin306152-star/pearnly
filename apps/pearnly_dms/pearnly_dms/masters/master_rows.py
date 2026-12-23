# -*- coding: utf-8 -*-
"""DMS 下拉主档行的解析与**单次登录内**的备忘。

关键区分（老产品踩过、这里保留）：**取数失败**（返回 `None`）和**主档是空的**
（返回 `[]`）是两件事。前者不能当成"这个人不在名册里"——
半份名册比取不到更危险，因为"查无此人"会变成瞎话。

照搬老产品 `services/erp/mrerp_dms_master_rows.py`。
"""

from __future__ import annotations

import json
from datetime import date
import logging
from typing import Any, Dict, List, Optional

from pearnly_core import site_time
from pearnly_dms.contracts.models import DMSMasterRef

logger = logging.getLogger(__name__)


def memo(client: Any) -> Dict[tuple, Any]:
    """这个客户端在本轮登录内的主档备忘（主档在一次登录期间不会变）。"""
    return client.__dict__.setdefault("_bshsd_memo", {})


def parse_rows(elemname: str, text: str) -> Optional[List[List[Any]]]:
    """解析 bshsd 的 JSON，并保住"空列表 vs 取数失败"这个区别。"""
    if not text.strip():
        return []
    try:
        rows = json.loads(text)
    except (ValueError, json.JSONDecodeError):
        rows = None
    if not isinstance(rows, list):
        logger.warning("[dms] bshsd %s：返回体不是 JSON 数组，按取数失败处理", elemname)
        return None
    return rows


#: 主档下拉行的前导三列 `[id, code, name]`；后面是 extra。
ROW_LEAD = 3

#: 车型下拉行（`txtcar`）里生产年份（`txtmanuyear`）的位置：行形 `[id, code, name, extra...]`，
#: 生产年份是 extra 第 10 项（`client_ops` 填订车单时同一顺序）。
CAR_MANUYEAR_EXTRA = 10
CAR_MANUYEAR_COLUMN = ROW_LEAD + CAR_MANUYEAR_EXTRA

#: 订车确认卡「车型规格」读的列号 → 语言包标签名（列号照老产品，真机勘察来的）。
CAR_DETAIL_COLUMNS = (
    (4, "brand"),
    (6, "type"),
    (8, "desc"),
    (10, "grade"),
    (12, "gear"),
    (CAR_MANUYEAR_COLUMN, "year"),
    (15, "engine"),
    (16, "price"),
)

#: 会话快照里车型行要留的列数：**所有**读快照车型行的函数用到的最后一列 + 1。
#: 2026-12-11 ris：快照只留 3 列，`car_manuyear` 永远读空，主档有年份的车型也被问年份；
#: 规格卡同样一直空着。新增读后面列的函数时把列号加进来（`tests/test_dms_snapshot_row_widths.py` 守着）。
CAR_ROW_WIDTH = max(CAR_MANUYEAR_COLUMN, *(index for index, _ in CAR_DETAIL_COLUMNS)) + 1


def car_manuyear(row: Optional[list]) -> str:
    """车型下拉行里的生产年份；没有这一列或为空返回 ""。"""
    index = CAR_MANUYEAR_COLUMN
    return str(row[index]).strip() if row and len(row) > index and row[index] is not None else ""


#: 公历 = 佛历 − 543。
BUDDHIST_OFFSET = 543


def valid_manuyear(text: str, *, today: Optional[date] = None) -> str:
    """员工输入的生产年份 → 存进 DMS 的公历年份；不合格返回 ""（原步重问）。

    同 DMS 原生订车单校验：不能空、必须 4 位数字。车型主档的年份都是公历（ris 2023–2026），
    员工按佛历填（如 2568）存进去就是错数据，所以落在佛历区间（≥ 2400 且 ≤ 当年佛历 + 1）的自动减 543；
    大于当年公历 + 1、又不在佛历区间的不收（主会话 2026-12-10 定）。"""
    value = str(text or "").strip()
    if not (len(value) == 4 and value.isascii() and value.isdigit()):
        return ""
    year, current = int(value), (today or site_time.today()).year
    if 2400 <= year <= current + BUDDHIST_OFFSET + 1:
        return str(year - BUDDHIST_OFFSET)
    if year > current + 1:
        return ""
    return value


def row_by_id(rows: Optional[List[list]], rid: str) -> Optional[list]:
    """按首列 id 命中一行；没有 → None。"""
    for row in rows or []:
        if row and str(row[0]) == str(rid):
            return row
    return None


def ref_from_row(row: list) -> DMSMasterRef:
    """主档行 → `DMSMasterRef`。行形照 DMS 惯例是 `[id, code, name, …]`。

    code/name 缺的时候逐级回落（code → id，name → code → id），
    因为有些主档只有两列，不能因此把名字丢掉。
    """
    return DMSMasterRef(
        id=str(row[0]),
        code=str(row[1]) if len(row) > 1 else str(row[0]),
        name=str(row[2]) if len(row) > 2 else (str(row[1]) if len(row) > 1 else ""),
        extra=tuple(row[3:]),
    )
