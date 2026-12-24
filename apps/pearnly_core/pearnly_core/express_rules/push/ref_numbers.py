# -*- coding: utf-8 -*-
"""票号放进 Express 参考号栏：放不下时的缩法，与缩过之后告诉人写成了什么（两产品共用；外部硬约束，12-24 M22）。

CC 桌面版缩过时回执 ``meta.notes.ref_written = {票面号: 写进 Express 的号}``（``companion ref_numbers.NOTE_REF_WRITTEN``），服务端留作
``meta.ref_written = [{printed, written}]``，与没写全的地址（`address_cut`）一起显示在写成结果处（`written_notes`）。旧版不报，照旧。
纯函数，不依赖框架。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping

REF_NO_BYTES = 15  # Express 的 REFNUM C(15)（APTRN / ISVAT / STTRN），按账套编码 cp874 计
SALES_REF_BYTES = 30  # Express 销售单的参考号栏 YOUREF C(30)（ARTRN）：代录的销项票号超长时缩到这么长
META = "ref_written"
MESSAGE = "push.ref_written"  # 「票号 {0} 超出 Express 栏位长度，写入票号：{1}」
ROWS_MAX, REF_MAX = 5, 140


def fit_ref_no(value: Any, limit: int = REF_NO_BYTES) -> str:
    """票号写进 Express 参考号栏的缩法（照 ``companion/src/companion/ref_numbers.fit_ref_no``，`tests/test_companion_contract.py`
    锁住两边一致）：放得下原样；放不下先去掉分隔符（- / . 空格），还放不下保留后面 limit 字节（流水号在后）。"""
    text = str(value or "").strip()

    def size(item: str) -> int:
        return len(item.encode("cp874", "replace"))

    if size(text) <= limit:
        return text
    compact = re.sub(r"[\s\-/.]", "", text)
    while size(compact) > limit:
        compact = compact[1:]
    return compact


def clean(raw: Any) -> List[Dict[str, str]]:
    """回执里的（``{票面号: 写进去的号}`` 或已净化的列表）→ ``[{printed, written}]``；认不出的、两边一样的不留。"""
    if isinstance(raw, Mapping):
        raw = [{"printed": printed, "written": written} for printed, written in raw.items()]
    out = []
    for row in raw[:ROWS_MAX] if isinstance(raw, list) else ():
        if not isinstance(row, Mapping) or not isinstance(row.get("written"), str):
            continue
        printed, written = str(row.get("printed") or "").strip()[:REF_MAX], row["written"].strip()[:SALES_REF_BYTES]
        if printed and written and printed != written:
            out.append({"printed": printed, "written": written})
    return out


def of(meta: Any) -> List[Dict[str, str]]:
    """一份回执 meta（原样存的或净化过的）里缩过的票号。"""
    if not isinstance(meta, Mapping):
        return []
    notes = meta.get("notes")
    return clean(meta.get(META)) or clean(notes.get(META) if isinstance(notes, Mapping) else None)


def text(rows: Any, translate: Callable[[str], str]) -> str:
    """给人看的那句；没有回空串。"""
    return "\n".join(translate(MESSAGE).format(row["printed"], row["written"]) for row in clean(rows))


__all__ = ["MESSAGE", "META", "REF_NO_BYTES", "SALES_REF_BYTES", "clean", "fit_ref_no", "of", "text"]
