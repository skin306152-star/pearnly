# -*- coding: utf-8 -*-
"""代录现购 HP / 现销 HS 时用哪种付款 / 收款方式（载荷 30 ``pay_method``，12-24）：存完读账套核它。

和直写同一道题、同一份答案（``companion.pay_method``）。Express 自己记的样子照 12-24 手工录的四张原生单：单头现金那栏 0、其他方式两栏 = 合计；
方式行恰好一行、编号以方式前缀开头；方式挂了户头的银行流水恰好一行、没挂的没有。凭证科目由 Express 按方式自己记，不另核。"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

METHOD_LINES = {"HP": "APRCPCQ", "HS": "ARRCPCQ"}
BANK_LINES = "BKTRN"
TABLES = (*METHOD_LINES.values(), BANK_LINES)
_HEAD = {"HP": ("CSHPAY", "CHQPAY", "CHQPAS", "PAYAMT"), "HS": ("CSHRCV", "CHQRCV", "CHQPAS", "RCVAMT")}  # 现金、其他方式、其中已过账、方式行的金额栏


def is_payment_key(text: str) -> bool:
    """AI 接手时不许按的付款页快捷键（F7 = 付款页签、Alt+A = 加一行）：选错户头是记错账，画面上看不出来。固定流程与配方别处都不用这两个键。"""
    parts = [part.strip().lower() for part in str(text or "").replace(" ", "+").split("+") if part.strip()]
    return "f7" in parts or "alt" in parts and "a" in parts


def tables(draft, base) -> tuple:
    """读回要看的表：选了付款方式的单加上方式行与银行流水，别的单照旧。"""
    return (*base, *(name for name in TABLES if name not in base)) if draft.pay_prefix else tuple(base)


def problems(draft, head: Dict, rows: Dict[str, List[Dict]]) -> List[Tuple[str, str, str]]:
    """``[(哪一项, 要的, 账套里的)]``，空 = 对；没选付款方式、或这几张表没读到的不判。"""
    from .book import _num, _text, money

    if not draft.pay_prefix or METHOD_LINES.get(draft.doc_type) not in rows:
        return []
    docnum, total = _text(head.get("DOCNUM")), draft.totals()["total"]
    cash, other, passed, amount = _HEAD[draft.doc_type]
    found = [(name, str(want), str(_num(head.get(name)))) for name, want in ((cash, money(0)), (other, total), (passed, total)) if _num(head.get(name)) != want]
    lines = [(_text(row.get("CHQNUM"))[:len(draft.pay_prefix)], _num(row.get(amount))) for row in rows[METHOD_LINES[draft.doc_type]]
             if not row.get("_del") and _text(row.get("RCPNUM")) == docnum]
    if lines != [(draft.pay_prefix, total)]:
        found.append(("method", f"{draft.pay_prefix} {total}", ", ".join(f"{prefix} {value}" for prefix, value in lines)))
    if BANK_LINES in rows:
        banked = [(_text(row.get("BNKACC")), _num(row.get("NETAMT"))) for row in rows[BANK_LINES] if not row.get("_del") and _text(row.get("VOUCHER")) == docnum]
        want = [(draft.pay_bank, total)] if draft.pay_bank else []
        if banked != want:
            found.append(("bank", ", ".join(f"{bank} {value}" for bank, value in want), ", ".join(f"{bank} {value}" for bank, value in banked)))
    return found


def settle(account_dir, payload: Dict) -> Tuple[Dict, Optional[Tuple[str, str]]]:
    """开录前按账套重新认这种方式（与直写同一个判法）→ ``(载荷, 拒录的 (错误码, 原文))``：前缀不在、科目改过、不能记账的不录。
    认得出的把它挂的户头一起写进载荷（:class:`draft.Draft` 的 ``pay_bank``），读回按它核银行流水。没带这个键的载荷原样。"""
    from .. import pay_method
    from ..guided_keys import PAY_METHOD_KEY

    found, refused = pay_method.plan(account_dir, payload)
    if refused or found is None:
        return payload, refused
    return {**payload, PAY_METHOD_KEY: {"prefix": found.prefix, "account": found.account, "bank": found.bank}}, None


__all__ = ["BANK_LINES", "METHOD_LINES", "TABLES", "is_payment_key", "problems", "settle", "tables"]
