# -*- coding: utf-8 -*-
"""代录现购 HP / 现销 HS 时用哪种付款 / 收款方式（载荷 30 ``pay_method``，12-24）：存完读账套核它。

和直写同一道题、同一份答案（``companion.pay_method``）。Express 自己记的样子照 12-24 手工录的四张原生单：单头现金那栏 0、其他方式两栏 = 合计；
方式行恰好一行、编号是「前缀 + 单号」；方式挂了户头的银行流水恰好一行、没挂的没有。凭证
在方式的科目上恰好记合计那么多：第二次保存断在最后时，单头、方式行都改了、凭证可能还记在现金上（12-24）。"""
from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional, Tuple

LEFT = "payment_left"  # 单已存完、记的是付现金，付款方式没改过去
PARTIAL = "partial_saved"
METHOD_LINES = {"HP": "APRCPCQ", "HS": "ARRCPCQ"}
BANK_LINES = "BKTRN"
JOURNAL_LINES = "GLJNLIT"
TABLES = (*METHOD_LINES.values(), BANK_LINES, JOURNAL_LINES)
_HEAD = {"HP": ("CSHPAY", "CHQPAY", "CHQPAS", "PAYAMT"), "HS": ("CSHRCV", "CHQRCV", "CHQPAS", "RCVAMT")}  # 现金、其他方式、其中已过账、方式行的金额栏


def is_payment_key(text: str) -> bool:
    """AI 接手时不许按的付款页快捷键（F7 = 付款页签、Alt+A = 加一行）：选错户头是记错账，画面上看不出来。固定流程与配方别处都不用这两个键。"""
    parts = [part.strip().lower() for part in str(text or "").replace(" ", "+").split("+") if part.strip()]
    return "f7" in parts or "alt" in parts and "a" in parts


def tables(draft, base) -> tuple:
    """读回要看的表：选了付款方式的单加上方式行与银行流水，别的单照旧。"""
    return (*base, *(name for name in TABLES if name not in base)) if draft.pay_prefix else tuple(base)


def problems(draft, head: Dict, rows: Dict[str, List[Dict]]) -> List[Tuple[str, str, str]]:
    """``[(哪一项, 要的, 账套里的)]``，空 = 对；没选付款方式的不判。选了的，要看的表有一张没读到就不能说对：回 ``unread``，交人核对（D-265）。"""
    from .book import _num, _text, money

    if not draft.pay_prefix or draft.doc_type not in METHOD_LINES:
        return []
    unread = [name for name in (METHOD_LINES[draft.doc_type], BANK_LINES, JOURNAL_LINES) if name not in rows]
    if unread:
        return [("unread", ", ".join(unread), "")]
    docnum, total = _text(head.get("DOCNUM")), draft.totals()["total"]
    cash, other, passed, amount = _HEAD[draft.doc_type]
    found = [(name, str(want), str(_num(head.get(name)))) for name, want in ((cash, money(0)), (other, total), (passed, total))
             if name in head and _num(head.get(name)) != want]   # 老账套没有的栏不比（同直写 ``pay_method.head_fields``）
    number = line_number(draft.pay_prefix, docnum)
    lines = [(_text(row.get("CHQNUM")), _num(row.get(amount))) for row in rows[METHOD_LINES[draft.doc_type]]
             if not row.get("_del") and _text(row.get("RCPNUM")) == docnum]
    if lines != [(number, total)]:
        found.append(("method", f"{number} {total}", ", ".join(f"{got} {value}" for got, value in lines)))
    if BANK_LINES in rows:
        banked = [(_text(row.get("BNKACC")), _num(row.get("NETAMT"))) for row in rows[BANK_LINES] if not row.get("_del") and _text(row.get("VOUCHER")) == docnum]
        want = [(draft.pay_bank, total)] if draft.pay_bank else []
        if banked != want:
            found.append(("bank", ", ".join(f"{bank} {value}" for bank, value in want), ", ".join(f"{bank} {value}" for bank, value in banked)))
    posted = _posted(draft, docnum, rows)
    if posted is not None and posted != total:
        found.append(("journal", f"{draft.pay_account} {total}", str(posted)))
    if posted is not None:   # 新的一行记上了、旧的现金行还没删：方式科目对、借贷不平
        sides = {side: sum((_num(row.get("AMOUNT")) for row in rows[JOURNAL_LINES] if not row.get("_del") and _text(row.get("VOUCHER")) == docnum
                            and _text(row.get("TRNTYP")) == side), Decimal(0)) for side in ("0", "1")}
        if sides["0"] != sides["1"]:
            found.append(("journal_balance", str(sides["0"]), str(sides["1"])))
    return found


def _posted(draft, docnum: str, rows: Dict[str, List[Dict]]) -> Optional[Decimal]:
    """凭证明细里这张单在方式科目上的合计；表没读到、不知道科目回 ``None``（不判）。"""
    from .book import _num, _text

    if JOURNAL_LINES not in rows or not draft.pay_account:
        return None
    return sum((_num(row.get("AMOUNT")) for row in rows[JOURNAL_LINES]
                if not row.get("_del") and _text(row.get("VOUCHER")) == docnum and _text(row.get("ACCNUM")) == draft.pay_account), Decimal(0))


def line_number(prefix: str, docnum: str) -> str:
    """Express 给方式行的编号：前缀 + 单号，从左截到 12 字（``CHQNUM``）。整个比，不只比前缀：「T」与「TN」都在时只比前缀会认错。"""
    from ..payment_methods import line_number as native

    return native(prefix, docnum)


def recorded_as_cash(draft, head: Dict, rows: Dict[str, List[Dict]]) -> bool:
    """这张单此刻完整地记着付现金：现金那栏 = 合计、其他方式两栏 0、没有方式行、没有银行流水、凭证没记到方式的科目（方式的科目就是账套
    现金科目的，两种记法凭证本来一样，不看它：97 本真账套里 86 本有这样的方式）。差一样就是改了一半，不能说成「记的是付现金」。"""
    from .book import _num, _text

    table = METHOD_LINES.get(draft.doc_type)
    if not draft.pay_prefix or table not in rows:
        return False
    docnum, (cash, other, passed, _amount) = _text(head.get("DOCNUM")), _HEAD[draft.doc_type]
    lines = [row for name, column in ((table, "RCPNUM"), (BANK_LINES, "VOUCHER")) for row in rows.get(name, ()) if not row.get("_del") and _text(row.get(column)) == docnum]
    return not lines and (draft.pay_is_cash or not _posted(draft, docnum, rows)) and all(name not in head or _num(head.get(name)) == want for name, want in ((cash, draft.totals()["total"]), (other, 0), (passed, 0)))


def clear_left_bank_line(book, doctype: str, docnum: str) -> bool:
    """半截的付款页（第二次保存断在「银行流水已写、方式行还没写」的约 0.3 秒里，12-26 真机 HP0000106）在 Express 里作废后，Express 按
    方式行找流水、找不到，户头上就还挂着一笔。重试这张时照 Express 作废正常单的样子（HP0000099、HP0000105）收掉：编号首字换成 ``*``、
    打删除标记，金额留着。单头已作废、方式行一条都没有、流水恰好一条且编号是「前缀 + 这个单号」，差一样就不动，回 ``False``。"""
    from .. import shared_write
    from .book import DOC_TYPES, _text

    table = METHOD_LINES.get(doctype)
    if table is None or not docnum:
        return False
    heads = book.rows_with(DOC_TYPES[doctype]["head"], "DOCNUM", [docnum])
    if len(heads) != 1 or _text(heads[0].get("DOCSTAT")).upper() != "C" or book.rows_with(table, "RCPNUM", [docnum]):
        return False
    lines = book.rows_with(BANK_LINES, "VOUCHER", [docnum])
    number = _text(lines[0].get("CHQNUM")) if len(lines) == 1 else ""
    if not number or number.startswith("*") or number not in {line_number(prefix, docnum) for prefix in (number[:1], number[:2])}:
        return False
    rec, at = shared_write.Recorder(book.dir), lines[0]["_row"] + 1   # 读取层从 0 数，写入层从 1 数
    rec.swap(BANK_LINES, at, {"CHQNUM": (lines[0]["CHQNUM"], "*" + number[1:])})
    rec.delete(BANK_LINES, at)
    shared_write.commit(rec)
    return True


def cash_docnum(found: Dict) -> str:
    """:func:`book.find_saved` 认出的「只差付款方式」那张的单号；没有、或不止留着这一张，回空串。"""
    partial = found.get("partial") or []
    return partial[0]["docnum"] if len(partial) == 1 and partial[0].get("cash") and not found.get("docnum") else ""


def left_reason(partial: Dict) -> str:
    return LEFT if partial.get("cash") else PARTIAL


def allowed(doctype: str, what: str = "forms") -> bool:
    """这种单能不能代录成选的付款方式：配方里真机走通的才有（``payment_page.forms``；挂银行户头的方式另看 ``banked``）。"""
    from .recipe import load

    return str(doctype or "").strip().upper() in load().payment_page[what]


def _sequence(account_dir, doctype: str, prefix: str) -> str:
    """Express 名单里敲哪两位（ISRUN.DOCCOD）能停到这种方式：现读这本账套。真账套里序号有重复的，重复的停不准，回空串。"""
    from .. import payment_methods as M

    rows = M.types(account_dir, M.PAYMENT_TYPES if doctype == "HP" else M.RECEIPT_TYPES)
    codes = {row["code"] for row in rows if row["prefix"] == prefix}
    code = codes.pop() if len(codes) == 1 else ""
    return code if len(code) == 2 and code.isdigit() and sum(row["code"] == code for row in rows) == 1 else ""


def settle(account_dir, payload: Dict) -> Tuple[Dict, Optional[Tuple[str, str]]]:
    """开录前按账套重新认这种方式（与直写同一个判法）→ ``(载荷, 拒录的 (错误码, 原文))``：前缀不在、科目改过、不能记账的不录。
    认得出的把它挂的户头和名单里的序号一起写进载荷（:class:`draft.Draft` 的 ``pay_bank``、``pay_seq``）。没带这个键的载荷原样。"""
    from .. import account_rules, pay_method
    from ..guided_keys import PAY_METHOD_KEY

    found, refused = pay_method.plan(account_dir, payload)
    if refused or found is None:
        return payload, refused
    seq = _sequence(account_dir, found.doctype, found.prefix)
    if not seq:
        return payload, ("OPERATOR_UNSUPPORTED", f"payment method {found.prefix!r} cannot be picked in the Express list by its sequence number")
    if found.bank and not allowed(found.doctype, "banked"):   # 挂户头的多写一行银行流水：这种单没走通过就不开（现购 12-26、现销 12-27 走通）
        return payload, ("OPERATOR_UNSUPPORTED", f"payment method {found.prefix!r} has a bank account, not proven for {found.doctype}")
    return {**payload, PAY_METHOD_KEY: {**payload[PAY_METHOD_KEY], "account": found.account, "bank": found.bank, "seq": seq,
                                       "is_cash": found.account == account_rules.default_account(account_dir, "ACCNUM00")}}, None


__all__ = ["BANK_LINES", "LEFT", "METHOD_LINES", "TABLES", "allowed", "cash_docnum", "clear_left_bank_line", "is_payment_key", "left_reason", "line_number", "problems", "recorded_as_cash", "settle", "tables"]
