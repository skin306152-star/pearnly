"""收银日汇总 HS（载荷 3，照写全路径通用回归插件，W2）：现销日汇总 + 两种非现金付款方式各一张普通日记账凭证（凭证号接当日已有的号、
普通日记账簿计数器有号时每张 +1、合成一条比对后改；科目余额标待重算按整天一次算）。没有唯一一本普通日记账簿（ISRUN GL / 00）跳过。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path


def _sales():
    spec = importlib.util.spec_from_file_location("regtype_sales_base", Path(__file__).resolve().parent / "sales.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_S = _sales()
TABLES = _S.TABLES
READBACK = ("pos_journal", "verify")
write = _S.write


def _receiving_accounts(acct: Path, skip):
    """两个能记账、不是现金 / 应收 / 收入 / 销项税的资产类科目（1 字头）当收款科目。"""
    from companion import account_rules

    out = []
    for r in _S.rows(acct, "GLACC"):
        acc = _S._text(r.get("ACCNUM"))
        if acc.startswith("1") and acc not in skip and _S._text(r.get("ACCTYP")) == "0" \
                and account_rules.postable_account(acct, acc):
            out.append(acc)
        if len(out) == 2:
            break
    return out


def plan(acct: Path):
    from companion import pos_journal

    got, why = _S.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, _customer = got
    if not cash:
        return None, "no postable cash account (ISINFO.ACCNUM00)"
    if not pos_journal.journal_prefix(acct):
        return None, "no single general journal book (ISRUN GL / 00)"
    banks = _receiving_accounts(acct, {cash, accounts["ar_acc"], accounts["revenue_acc"], accounts["vat_output_acc"]})
    if len(banks) < 2:
        return None, "fewer than two postable receiving accounts"
    body = _S.payload(acct, "HS", day, accounts, cash, _S.existing(_S._text(next(
        (r["CUSCOD"] for r in _S.rows(acct, "ARMAS") if _S._text(r.get("CUSCOD"))), ""))),
        [_S.line("ขายหน้าร้าน", "", 1, "100.00", "direct_account")], ref="B2610130001-9")
    body.update(payload_version=3, items=[], items_status="empty")  # 日汇总不带明细（金额照上面这一行算好的单头）
    total = Decimal(body["total_amount"])
    transfers = [{"acc": banks[0], "amount": "20.00", "label": "พร้อมเพย์"},
                 {"acc": banks[1], "amount": "10.00", "label": "บัตรเครดิต"}]
    body["pos"] = {"first": "B2610130001", "last": "B2610130009", "count": 9, "docnum": "auto",
                   "cash": format(total - Decimal("30.00"), "f"), "transfers": transfers}
    return body, ""
