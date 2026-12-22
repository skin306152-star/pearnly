# -*- coding: utf-8 -*-
"""新建对方档的地址放不下（Express 地址三栏合计供应商 120、客户 130 字，外部硬约束，12-22 H12）：没写进去的那一截随写成结果说出来。

CC 桌面版回执 ``meta.notes.address_cut = {对方码: 没写进去的那一截}``（`master_create.NOTE_ADDRESS_CUT`），服务端留作
``meta.address_cut = [{code, rest}]``。单照样算写成，不算核对不符（不降自动推的档、不标失败）。显示在写成结果处：ERP 单据的
Express 弹窗、LINE 结果、CC；Cowork 录入详情与列表、LINE 结果、CC。纯函数，不依赖框架。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping

META = "address_cut"
MESSAGE = "push.address_cut"  # 「{0} 的地址超出 Express 栏位长度，未写入：{1}」
ROWS_MAX, CODE_MAX, REST_MAX = 10, 20, 500  # 一张单只新建一个对方；一截最多 500 字，更长的末尾带省略号


def clean(raw: Any) -> List[Dict[str, str]]:
    """回执里的（``{码: 截}`` 或已净化的列表）→ ``[{code, rest}]``；认不出的回空列表。"""
    if isinstance(raw, Mapping):
        raw = [{"code": code, "rest": rest} for code, rest in raw.items()]
    out = []
    for row in raw[:ROWS_MAX] if isinstance(raw, list) else ():
        if not isinstance(row, Mapping) or not isinstance(row.get("rest"), str):
            continue
        code, rest = str(row.get("code") or "").strip()[:CODE_MAX], " ".join(row["rest"].split())
        if code and rest:
            out.append({"code": code, "rest": rest if len(rest) <= REST_MAX else rest[:REST_MAX - 1] + "…"})
    return out


def of(meta: Any) -> List[Dict[str, str]]:
    """一份回执 meta（原样存的或净化过的）里没写全的地址。"""
    if not isinstance(meta, Mapping):
        return []
    notes = meta.get("notes")
    return clean(meta.get(META)) or clean(notes.get(META) if isinstance(notes, Mapping) else None)


def text(rows: Any, translate: Callable[[str], str]) -> str:
    """给人看的那句（一家一行）；没有回空串。"""
    return "\n".join(translate(MESSAGE).format(row["code"], row["rest"]) for row in clean(rows))


__all__ = ["MESSAGE", "META", "clean", "of", "text"]
