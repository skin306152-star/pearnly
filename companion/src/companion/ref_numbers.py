# -*- coding: utf-8 -*-
"""票号放进 Express 参考号栏的缩法（采购直写与代录、代录销售、库存单共用）。纯函数，不读账套、不依赖别的库。"""
from __future__ import annotations

import re

REF_NO_BYTES = 15  # Express 的 REFNUM C(15)（APTRN / ISVAT），按账套编码 cp874 计
SALES_REF_BYTES = 30  # Express 销售单的参考号栏 YOUREF C(30)（ARTRN）：代录的销售票号进这一栏


# 缩过时随回执报写成了什么：``meta.notes.ref_written = {票面号: 写进 Express 的号}``（与服务端 ``express_rules.push.ref_numbers.META`` 同名）
NOTE_REF_WRITTEN = "ref_written"


def written_note(payload: dict, *, operator: bool = False) -> dict:
    """这张单写成以后要报的 ``{票面号: 写进去的号}``；没缩过回空。直写的销项超长不写（`dbf_sales`），收款单的参考号是我方单号、
    栏位够长，都没有。"""
    direction = str(payload.get("direction") or "purchase").strip().lower()
    if direction not in ("purchase", "stock") and not (operator and direction == "sales"):
        return {}
    if direction == "stock" and (payload.get("action") or str(payload.get("doctype") or "").strip().upper() in ("TK", "RL")):
        return {}   # 盘点、调拨的参考号栏照原生留空，作废不写票号
    printed = str(payload.get("ref_no") or "").strip()
    written = fit_ref_no(printed, SALES_REF_BYTES if direction == "sales" else REF_NO_BYTES)
    return {printed: written} if written != printed else {}


def fit_ref_no(value, limit: int = REF_NO_BYTES) -> str:
    """票号放进 Express 的 REFNUM：放得下原样；放不下先去掉分隔符（- / . 空格），还放不下保留后面 limit 字节
    （流水号在后）。会计手录超长票号也是这样缩（10-09 实测：简易税票号 G0012-69-0045871 共 16 位，停在「字段太长」）。
    用于进项（供应商的票号）与代录的销项（票号只进参考号栏，``SALES_REF_BYTES``，主会话 12-23）；直写的销项要把票号写进税表，
    那里的号要和印出来的一致，超长照旧拦下（`dbf_sales`）。"""
    text = str(value or "").strip()

    def size(item: str) -> int:
        return len(item.encode("cp874", "replace"))

    if size(text) <= limit:
        return text
    compact = re.sub(r"[\s\-/.]", "", text)
    while size(compact) > limit:
        compact = compact[1:]
    return compact
